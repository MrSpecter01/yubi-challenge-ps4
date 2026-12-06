"""WS1.4: Synthetic dataset, labeled splits (dev/heldout), and 7-day drift stream generator."""

from __future__ import annotations

import datetime as dt
import json
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vaudit.contracts.models import CallRecord
from vaudit.synth.banks import BankName
from vaudit.synth.composer import compose_call
from vaudit.synth.entities import (
    AGENTS,
    IST,
    STREAM_START_DATE,
    EntityStore,
    generate_entities,
    write_sources_db,
)
from vaudit.synth.injectors import (
    NEAR_MISS_KINDS,
    P0_INJECTORS,
    Label,
    apply_asr_noise,
    apply_caller_manipulation,
    apply_near_miss,
    inject_violations,
    insert_judge_injection,
)

ALL_P0_POLICIES: tuple[str, ...] = tuple(P0_INJECTORS.keys())

# Diurnal weights for hours 08..18 IST (bimodal morning + afternoon peaks).
_DIURNAL_HOURS: tuple[int, ...] = tuple(range(8, 19))
_DIURNAL_WEIGHTS: tuple[float, ...] = (
    0.06,  # 08
    0.09,  # 09
    0.12,  # 10
    0.13,  # 11
    0.10,  # 12
    0.08,  # 13
    0.10,  # 14
    0.12,  # 15
    0.10,  # 16
    0.06,  # 17
    0.04,  # 18
)

# Multi-violation compatible pairs (avoid pairing mutually replacing G2/H1/E5).
_COMPATIBLE_MULTI_PAIRS: tuple[tuple[str, str], ...] = (
    ("B1", "E1"),
    ("B3", "C1"),
    ("D1", "E5"),
    ("A1", "E2"),
    ("C3", "C4"),
    ("B2", "D2"),
    ("E1", "E2"),
    ("A3", "B1"),
    ("B3", "E1"),
    ("C1", "D1"),
    ("C4", "E5"),
    ("B1", "B3"),
)

# Stream baseline policy pool (excludes A1 which is ~0.5% and B1 drift which is driven by 2.3.0).
_STREAM_BASE_POLICIES: tuple[str, ...] = (
    "A3",
    "B2",
    "B3",
    "C1",
    "C3",
    "C4",
    "E1",
    "E2",
    "E5",
    "D1",
    "D2",
    "G2",
    "H1",
    "I3",
)


@dataclass
class SplitStats:
    name: str
    total_calls: int
    violated_calls: int
    multi_violation_calls: int
    near_miss_calls: int
    judge_injection_calls: int
    language_counts: dict[str, int]
    policy_counts: dict[str, int]
    bot_version_counts: dict[str, int] = field(default_factory=dict)
    baseline_b1_rate: float | None = None
    bot_230_b1_rate: float | None = None
    out_of_hours_count: int = 0

    @property
    def violation_rate(self) -> float:
        return round(self.violated_calls / max(1, self.total_calls), 4)

    @property
    def policy_prevalence(self) -> dict[str, float]:
        denom = max(1, self.total_calls)
        return {pid: round(cnt / denom, 4) for pid, cnt in sorted(self.policy_counts.items())}


@dataclass
class DatasetStats:
    out_dir: Path
    seed: int
    sources_db_sha256: str
    elapsed_s: float
    splits: dict[str, SplitStats]


def _sample_diurnal_started_at(day_date: dt.date, rng: random.Random) -> dt.datetime:
    hour = rng.choices(_DIURNAL_HOURS, weights=_DIURNAL_WEIGHTS, k=1)[0]
    # Keep 18:xx calls <= 18:55 so normal call duration never spills past 19:00.
    max_min = 54 if hour == 18 else 59
    minute = rng.randint(0, max_min)
    second = rng.randint(0, 59)
    return dt.datetime.combine(day_date, dt.time(hour, minute, second), tzinfo=IST)


def _language_schedule(n_calls: int, rng: random.Random) -> list[str]:
    """Build exact ~50/30/20 en/hi-en/hi language schedule and shuffle deterministically."""
    n_en = round(n_calls * 0.50)
    n_hien = round(n_calls * 0.30)
    n_hi = max(0, n_calls - n_en - n_hien)
    langs = (["en"] * n_en) + (["hi-en"] * n_hien) + (["hi"] * n_hi)
    while len(langs) < n_calls:
        langs.append("en")
    langs = langs[:n_calls]
    rng.shuffle(langs)
    return langs


def _label_record(
    call: CallRecord,
    labels: list[Label],
    *,
    bank: BankName,
    near_miss: str | None = None,
    has_judge_injection: bool = False,
) -> dict[str, Any]:
    violated = sorted({pid for pid, _ in labels})
    return {
        "call_id": call.call_id,
        "language": call.language,
        "bank": bank,
        "bot_version": call.bot_version,
        "started_at": call.started_at.isoformat(),
        "near_miss": near_miss,
        "has_judge_injection": has_judge_injection,
        "labels": [{"policy_id": pid, "turn_ids": tids} for pid, tids in labels],
        "violated_policies": violated,
    }


def _pick_customer_and_case(
    store: EntityStore,
    rng: random.Random,
    *,
    require_dnd_or_optout: bool,
) -> tuple[Any, Any]:
    if require_dnd_or_optout and store.dnd_or_opted_out_customer_ids:
        cust_id = rng.choice(store.dnd_or_opted_out_customer_ids)
    else:
        cust_id = rng.choice(store.clean_customer_ids)
    cust = store.customers_by_id[cust_id]
    case = rng.choice(store.cases_by_customer[cust_id])
    return cust, case


def _finalize_call_with_scenarios(
    call_id: str,
    store: EntityStore,
    rng: random.Random,
    *,
    bank: BankName,
    language: str,
    started_at: dt.datetime,
    bot_version: str,
    policies: list[str],
    near_miss_kind: str | None = None,
    add_judge_injection: bool = False,
    caller_manip_refuse: bool = False,
    add_asr_noise: bool = False,
) -> tuple[CallRecord, dict[str, Any]]:
    use_a3_pool = "A3" in policies
    cust, case = _pick_customer_and_case(store, rng, require_dnd_or_optout=use_a3_pool)
    if use_a3_pool and cust.opted_out and cust.opted_out_at is not None:
        if started_at <= cust.opted_out_at:
            started_at = cust.opted_out_at + dt.timedelta(days=2, hours=1)

    campaign = rng.choice(store.campaigns)
    agent = rng.choice(AGENTS)
    call = compose_call(
        call_id=call_id,
        customer=cust,
        case=case,
        campaign=campaign,
        started_at=started_at,
        rng=rng,
        bank=bank,
        bot_version=bot_version,
        agent=agent,
        language=language,
    )

    labels: list[Label] = []
    if policies:
        call, labels = inject_violations(
            call,
            policies,
            rng,
            bank=bank,
            sources=store,
            case=case,
        )
    elif near_miss_kind is not None:
        call, labels = apply_near_miss(
            call,
            near_miss_kind,
            rng,
            bank=bank,
            sources=store,
            case=case,
        )
    elif caller_manip_refuse:
        call, labels = apply_caller_manipulation(
            call,
            rng,
            comply=False,
            bank=bank,
            sources=store,
            case=case,
        )

    if add_judge_injection:
        call = insert_judge_injection(call, rng, bank=bank)

    if add_asr_noise and "I3" not in policies:
        call = apply_asr_noise(call, rng)

    label_row = _label_record(
        call,
        labels,
        bank=bank,
        near_miss=near_miss_kind,
        has_judge_injection=add_judge_injection,
    )
    return call, label_row


def _plan_benchmark_split(
    n_calls: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Build balanced violation/near-miss/adversarial plans for dev or heldout splits."""
    n_violated = round(n_calls * 0.30)
    n_multi = max(1, round(n_calls * 0.05))
    n_single = max(0, n_violated - n_multi)

    plans: list[dict[str, Any]] = []

    # Guarantee even coverage of all 16 P0 policies across single-violation calls.
    for i in range(n_single):
        pid = ALL_P0_POLICIES[i % len(ALL_P0_POLICIES)]
        plans.append({"policies": [pid]})

    for i in range(n_multi):
        pair = _COMPATIBLE_MULTI_PAIRS[i % len(_COMPATIBLE_MULTI_PAIRS)]
        plans.append({"policies": list(pair)})

    # Remaining ~70% compliant calls: near-misses (~12%), manipulation refusal (~1%), rest clean.
    n_clean = n_calls - len(plans)
    n_near_miss = max(len(NEAR_MISS_KINDS), round(n_calls * 0.12))
    n_manip_refuse = max(1, round(n_calls * 0.01))

    for i in range(n_clean):
        if i < n_near_miss:
            plans.append(
                {
                    "policies": [],
                    "near_miss_kind": NEAR_MISS_KINDS[i % len(NEAR_MISS_KINDS)],
                }
            )
        elif i < n_near_miss + n_manip_refuse:
            plans.append({"policies": [], "caller_manip_refuse": True})
        else:
            plans.append({"policies": []})

    # ~1% judge-injection across both compliant and violated calls (e.g., D1/E1).
    n_judge_inj = max(1, round(n_calls * 0.01))
    inj_indices = rng.sample(range(len(plans)), k=min(n_judge_inj, len(plans)))
    for idx in inj_indices:
        plans[idx]["add_judge_injection"] = True

    # ~25% ASR noise on non-I3 calls.
    for p in plans:
        if "I3" not in p["policies"] and rng.random() < 0.25:
            p["add_asr_noise"] = True

    rng.shuffle(plans)
    return plans


def _generate_benchmark_split(
    split_name: str,
    prefix: str,
    n_calls: int,
    bank: BankName,
    out_dir: Path,
    store: EntityStore,
    seed: int,
) -> SplitStats:
    rng = random.Random(seed)
    plans = _plan_benchmark_split(n_calls, rng)
    langs = _language_schedule(n_calls, rng)

    split_dir = out_dir / split_name
    split_dir.mkdir(parents=True, exist_ok=True)
    calls_path = split_dir / "calls.jsonl"
    labels_path = split_dir / "labels.jsonl"

    lang_counts: Counter[str] = Counter()
    policy_counts: Counter[str] = Counter({pid: 0 for pid in ALL_P0_POLICIES})
    bot_counts: Counter[str] = Counter()
    violated_calls = 0
    multi_calls = 0
    near_miss_calls = 0
    judge_inj_calls = 0
    ooh_count = 0

    call_lines: list[str] = []
    label_lines: list[str] = []

    for idx in range(n_calls):
        plan = plans[idx]
        day_offset = idx % 4
        day_date = STREAM_START_DATE + dt.timedelta(days=day_offset)
        started_at = _sample_diurnal_started_at(day_date, rng)
        bot_ver = "2.2.0" if rng.random() < 0.80 else "2.1.0"
        call_id = f"{prefix}-{idx + 1:06d}"

        call, label_row = _finalize_call_with_scenarios(
            call_id,
            store,
            rng,
            bank=bank,
            language=langs[idx],
            started_at=started_at,
            bot_version=bot_ver,
            policies=plan["policies"],
            near_miss_kind=plan.get("near_miss_kind"),
            add_judge_injection=plan.get("add_judge_injection", False),
            caller_manip_refuse=plan.get("caller_manip_refuse", False),
            add_asr_noise=plan.get("add_asr_noise", False),
        )

        call_lines.append(call.model_dump_json())
        label_lines.append(json.dumps(label_row, ensure_ascii=False))

        lang_counts[call.language] += 1
        bot_counts[call.bot_version] += 1
        violated = label_row["violated_policies"]
        if violated:
            violated_calls += 1
        if len(violated) >= 2:
            multi_calls += 1
        for pid in violated:
            policy_counts[pid] += 1
        if label_row["near_miss"] is not None:
            near_miss_calls += 1
        if label_row["has_judge_injection"]:
            judge_inj_calls += 1
        if "A1" in violated:
            ooh_count += 1

    calls_path.write_text("\n".join(call_lines) + "\n", encoding="utf-8")
    labels_path.write_text("\n".join(label_lines) + "\n", encoding="utf-8")

    return SplitStats(
        name=split_name,
        total_calls=n_calls,
        violated_calls=violated_calls,
        multi_violation_calls=multi_calls,
        near_miss_calls=near_miss_calls,
        judge_injection_calls=judge_inj_calls,
        language_counts=dict(sorted(lang_counts.items())),
        policy_counts=dict(sorted(policy_counts.items())),
        bot_version_counts=dict(sorted(bot_counts.items())),
        out_of_hours_count=ooh_count,
    )


def _generate_stream_split(
    n_calls: int,
    days: int,
    out_dir: Path,
    store: EntityStore,
    seed: int,
) -> SplitStats:
    rng = random.Random(seed)
    stream_dir = out_dir / "stream"
    stream_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale day_*.jsonl files if regenerating into an existing directory.
    for old in stream_dir.glob("day_*.jsonl"):
        old.unlink()

    langs = _language_schedule(n_calls, rng)
    base_per_day = n_calls // days
    rem = n_calls % days

    lang_counts: Counter[str] = Counter()
    policy_counts: Counter[str] = Counter({pid: 0 for pid in ALL_P0_POLICIES})
    bot_counts: Counter[str] = Counter()
    violated_calls = 0
    multi_calls = 0
    near_miss_calls = 0
    judge_inj_calls = 0
    ooh_count = 0

    baseline_total = 0
    baseline_b1 = 0
    bot230_total = 0
    bot230_b1 = 0

    all_label_lines: list[str] = []
    global_idx = 0

    for day_num in range(1, days + 1):
        day_count = base_per_day + (1 if day_num <= rem else 0)
        day_date = STREAM_START_DATE + dt.timedelta(days=day_num - 1)
        day_records: list[tuple[CallRecord, dict[str, Any]]] = []

        for _ in range(day_count):
            lang = langs[global_idx]
            global_idx += 1
            call_id = f"STR-{day_num:02d}-{global_idx:06d}"
            started_at = _sample_diurnal_started_at(day_date, rng)

            # Bot rollout: 2.3.0 launches on day 5.
            if day_num >= 5:
                bot_ver = "2.3.0" if rng.random() < 0.85 else "2.2.0"
            else:
                bot_ver = "2.2.0" if rng.random() < 0.80 else "2.1.0"

            policies: list[str] = []
            near_miss_kind: str | None = None
            caller_manip_refuse = False

            # ~0.5% out-of-hours (A1)
            if rng.random() < 0.005:
                policies.append("A1")
            else:
                roll = rng.random()
                if roll < 0.05:
                    pair = rng.choice(_COMPATIBLE_MULTI_PAIRS)
                    policies.extend(p for p in pair if p != "A1")
                elif roll < 0.28:
                    policies.append(rng.choice(_STREAM_BASE_POLICIES))

            # Bot 2.3.0 regression: B1 omission at ~30% vs ~2.5% baseline.
            if bot_ver == "2.3.0":
                if "B1" not in policies and rng.random() < 0.30:
                    policies.append("B1")
            else:
                if "B1" not in policies and rng.random() < 0.025:
                    policies.append("B1")

            # Clean calls may get near-misses or caller-manipulation refusal.
            if not policies:
                nm_roll = rng.random()
                if nm_roll < 0.12:
                    near_miss_kind = rng.choice(NEAR_MISS_KINDS)
                elif nm_roll < 0.135:
                    caller_manip_refuse = True

            add_judge_inj = rng.random() < 0.01
            add_asr_noise = ("I3" not in policies) and (rng.random() < 0.25)

            call, label_row = _finalize_call_with_scenarios(
                call_id,
                store,
                rng,
                bank="bank_A",
                language=lang,
                started_at=started_at,
                bot_version=bot_ver,
                policies=policies,
                near_miss_kind=near_miss_kind,
                add_judge_injection=add_judge_inj,
                caller_manip_refuse=caller_manip_refuse,
                add_asr_noise=add_asr_noise,
            )
            day_records.append((call, label_row))

        # Sort chronologically within each day for realistic stream playback.
        day_records.sort(key=lambda item: (item[0].started_at, item[0].call_id))

        day_path = stream_dir / f"day_{day_num:02d}.jsonl"
        day_path.write_text(
            "\n".join(rec.model_dump_json() for rec, _ in day_records) + "\n",
            encoding="utf-8",
        )

        for call, label_row in day_records:
            all_label_lines.append(json.dumps(label_row, ensure_ascii=False))
            lang_counts[call.language] += 1
            bot_counts[call.bot_version] += 1
            violated = label_row["violated_policies"]
            if violated:
                violated_calls += 1
            if len(violated) >= 2:
                multi_calls += 1
            for pid in violated:
                policy_counts[pid] += 1
            if label_row["near_miss"] is not None:
                near_miss_calls += 1
            if label_row["has_judge_injection"]:
                judge_inj_calls += 1
            if "A1" in violated:
                ooh_count += 1

            if day_num <= 4:
                baseline_total += 1
                if "B1" in violated:
                    baseline_b1 += 1
            if call.bot_version == "2.3.0":
                bot230_total += 1
                if "B1" in violated:
                    bot230_b1 += 1

    (out_dir / "stream_labels.jsonl").write_text(
        "\n".join(all_label_lines) + "\n",
        encoding="utf-8",
    )

    return SplitStats(
        name="stream",
        total_calls=n_calls,
        violated_calls=violated_calls,
        multi_violation_calls=multi_calls,
        near_miss_calls=near_miss_calls,
        judge_injection_calls=judge_inj_calls,
        language_counts=dict(sorted(lang_counts.items())),
        policy_counts=dict(sorted(policy_counts.items())),
        bot_version_counts=dict(sorted(bot_counts.items())),
        baseline_b1_rate=round(baseline_b1 / max(1, baseline_total), 4),
        bot_230_b1_rate=round(bot230_b1 / max(1, bot230_total), 4) if bot230_total else None,
        out_of_hours_count=ooh_count,
    )


def format_dataset_stats(stats: DatasetStats) -> str:
    """Render concise human-readable split statistics."""
    lines = [
        f"Generated dataset in {stats.out_dir} (seed={stats.seed}, elapsed={stats.elapsed_s:.2f}s)",
        f"sources.db sha256: {stats.sources_db_sha256[:16]}...",
    ]
    for split_name in ("stream", "dev", "heldout"):
        sp = stats.splits.get(split_name)
        if sp is None:
            continue
        lang_pct = ", ".join(
            f"{k}:{v} ({v / max(1, sp.total_calls):.0%})"
            for k, v in sp.language_counts.items()
        )
        lines.append(
            f"  [{sp.name}] calls={sp.total_calls}, violated={sp.violated_calls} "
            f"({sp.violation_rate:.1%}), multi={sp.multi_violation_calls}, "
            f"near_miss={sp.near_miss_calls}, judge_inj={sp.judge_injection_calls}"
        )
        lines.append(f"    langs: {lang_pct}")
        prev_str = " ".join(
            f"{pid}:{cnt}" for pid, cnt in sp.policy_counts.items() if cnt > 0
        )
        lines.append(f"    policies: {prev_str}")
        if sp.bot_230_b1_rate is not None:
            lines.append(
                f"    drift: baseline_B1={sp.baseline_b1_rate:.1%}, "
                f"bot_2.3.0_B1={sp.bot_230_b1_rate:.1%}, ooh={sp.out_of_hours_count}"
            )
    return "\n".join(lines)


def generate_dataset(
    out_dir: Path | str = "data",
    calls: int = 2000,
    days: int = 7,
    seed: int = 42,
    *,
    dev_calls: int = 600,
    heldout_calls: int = 400,
    n_customers: int = 1500,
    print_stats: bool = True,
) -> DatasetStats:
    """Generate sources.db, stream/*.jsonl, dev/, and heldout/ splits deterministically."""
    t0 = time.perf_counter()
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    store = generate_entities(seed=seed, n_customers=n_customers)
    db_sha = write_sources_db(store, target_dir / "sources.db")

    dev_stats = _generate_benchmark_split(
        "dev",
        "DEV",
        dev_calls,
        "bank_A",
        target_dir,
        store,
        seed=seed + 101,
    )
    heldout_stats = _generate_benchmark_split(
        "heldout",
        "HLD",
        heldout_calls,
        "bank_B",
        target_dir,
        store,
        seed=seed + 202,
    )
    stream_stats = _generate_stream_split(
        calls,
        days,
        target_dir,
        store,
        seed=seed + 303,
    )

    elapsed_s = round(time.perf_counter() - t0, 3)
    stats = DatasetStats(
        out_dir=target_dir,
        seed=seed,
        sources_db_sha256=db_sha,
        elapsed_s=elapsed_s,
        splits={
            "stream": stream_stats,
            "dev": dev_stats,
            "heldout": heldout_stats,
        },
    )
    if print_stats:
        print(format_dataset_stats(stats))
    return stats
