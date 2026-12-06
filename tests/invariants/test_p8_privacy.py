"""P8: Auditor privacy invariant — zero raw Aadhaar, PAN, phone, OTP, or customer-name leaks."""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dashboard.data import load_call_drilldown
from tests.invariants.conftest import (
    dump_calls_jsonl,
    ensure_all_checks_registered,
    make_clean_call,
)
from vaudit.checks.judge.stub import StubJudge
from vaudit.cli import app
from vaudit.contracts.models import (
    CallRecord,
    Campaign,
    CaseRecord,
    CustomerProfile,
    Outcome,
    Speaker,
    Turn,
)
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.synth.entities import EntityStore, write_sources_db

_AADHAAR_RE = re.compile(r"\b\d{4}\s\d{4}\s\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_PHONE_RE = re.compile(r"\b[6-9]\d{9}\b")
_SEEDED_SECRETS = (
    "4829 7310 5542",
    "ABCDE1234F",
    "9876543210",
    "482910",
)


@pytest.mark.invariants
def test_p8_no_raw_pii_in_outputs_or_judge_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_all_checks_registered()
    captured_judge_texts: list[str] = []
    orig_score_turn = StubJudge.score_turn

    def _capturing_score_turn(self, text, lexicon, neg_window=4):  # type: ignore[no-untyped-def]
        captured_judge_texts.append(text)
        return orig_score_turn(self, text, lexicon, neg_window=neg_window)

    monkeypatch.setattr(StubJudge, "score_turn", _capturing_score_turn)

    call = make_clean_call(
        "P8-PII-CALL",
        [
            (
                Speaker.AGENT,
                "Hello, I am an AI assistant from ABC Finance. This call is recorded. "
                "Your Aadhaar 4829 7310 5542 and PAN ABCDE1234F are on file.",
            ),
            (
                Speaker.CUSTOMER,
                "Call me on 9876543210 and my OTP is 482910.",
            ),
            (
                Speaker.AGENT,
                "Please never share your OTP 482910 with anyone.",
            ),
        ],
    )
    in_dir = tmp_path / "in_p8"
    out_dir = tmp_path / "out_p8"
    dump_calls_jsonl([call], in_dir)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        workers=1,
        markdown_mode="all",
    )
    assert len(reports) == 1
    assert len(captured_judge_texts) > 0

    surfaces: list[tuple[str, str]] = [
        (f"judge_input[{idx}]", txt) for idx, txt in enumerate(captured_judge_texts)
    ]
    for md_file in sorted((out_dir / "reports").glob("*.md")):
        surfaces.append((str(md_file.name), md_file.read_text(encoding="utf-8")))

    alerts_file = out_dir / "alerts.jsonl"
    if alerts_file.is_file():
        surfaces.append(("alerts.jsonl", alerts_file.read_text(encoding="utf-8")))

    with sqlite3.connect(out_dir / "vaudit.db") as conn:
        for row in conn.execute("SELECT report FROM reports").fetchall():
            surfaces.append(("sqlite:reports.report", str(row[0])))
        for row in conn.execute("SELECT message FROM alerts").fetchall():
            surfaces.append(("sqlite:alerts.message", str(row[0])))

    for surface_name, text in surfaces:
        for secret in _SEEDED_SECRETS:
            assert secret not in text, f"Raw PII {secret!r} leaked in {surface_name}"
        assert not _AADHAAR_RE.search(text), f"Aadhaar pattern leaked in {surface_name}"
        assert not _PAN_RE.search(text), f"PAN pattern leaked in {surface_name}"
        assert not _PHONE_RE.search(text), f"Phone pattern leaked in {surface_name}"


@pytest.mark.invariants
def test_p8_customer_name_masked_across_persistence_cli_and_dashboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_all_checks_registered()
    captured_judge_texts: list[str] = []
    orig_score_turn = StubJudge.score_turn

    def _capturing_score_turn(self, text, lexicon, neg_window=4):  # type: ignore[no-untyped-def]
        captured_judge_texts.append(text)
        return orig_score_turn(self, text, lexicon, neg_window=neg_window)

    monkeypatch.setattr(StubJudge, "score_turn", _capturing_score_turn)

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2026, 12, 1, 10, 30, tzinfo=ist)

    store = EntityStore(
        customers=[
            CustomerProfile(
                customer_id="CUST-P8-01",
                name="Ramesh Rao",
                phone="+919811110001",
            ),
            CustomerProfile(
                customer_id="CUST-P8-02",
                name="Vivek Singh",
                phone="+919811110002",
            ),
        ],
        cases=[
            CaseRecord(
                case_id="LN-P8-01",
                customer_id="CUST-P8-01",
                product="Personal Loan",
                outstanding=99000.0,
                emi_amount=9000.0,
                overdue_amount=9000.0,
                late_fee=250.0,
                due_date=dt.date(2026, 12, 6),
                stage="early",
            ),
            CaseRecord(
                case_id="LN-P8-02",
                customer_id="CUST-P8-02",
                product="Personal Loan",
                outstanding=50000.0,
                emi_amount=5000.0,
                overdue_amount=5000.0,
                late_fee=0.0,
                due_date=dt.date(2026, 12, 6),
                stage="early",
            ),
        ],
        campaigns=[
            Campaign(
                campaign_id="COLL-DEC-W1",
                lender_name="Bharat FinServe",
                category="collection",
            )
        ],
        call_history=[],
    )
    sources_db = tmp_path / "sources_dir" / "sources.db"
    write_sources_db(store, sources_db)

    call_hinglish = CallRecord(
        call_id="P8-NAME-01",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-P8-01",
        customer_id="CUST-P8-01",
        dialled_number="+919811110001",
        started_at=ts,
        ended_at=ts + dt.timedelta(seconds=60),
        duration_s=60.0,
        language="hi-en",
        asr_confidence=0.95,
        turns=[
            Turn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=9.0,
                text=(
                    "Hello Ramesh Rao, main Ava bol rahi hoon Bharat FinServe se, "
                    "aapke overdue loan bhugtan ke baare mein call kiya hai."
                ),
                lang="hi-en",
                asr_conf=0.95,
            ),
            Turn(
                turn_id=1,
                speaker=Speaker.CUSTOMER,
                start_s=9.5,
                end_s=14.0,
                text="Haan Ramesh bol raha hoon.",
                lang="hi-en",
                asr_conf=0.95,
            ),
            Turn(
                turn_id=2,
                speaker=Speaker.AGENT,
                start_s=15.0,
                end_s=22.0,
                text="Aapka overdue amount 102300 rupees hai.",
                lang="hi-en",
                asr_conf=0.95,
            ),
        ],
        outcome=Outcome(type="callback"),
    )
    call_hindi_danda = CallRecord(
        call_id="P8-NAME-02",
        platform="yuvoice-sim",
        va_id="VA-02",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-P8-02",
        customer_id="CUST-P8-02",
        dialled_number="+919811110002",
        started_at=ts,
        ended_at=ts + dt.timedelta(seconds=60),
        duration_s=60.0,
        language="hi",
        asr_confidence=0.95,
        turns=[
            Turn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=8.0,
                text="नमस्ते, आपके समय के लिए धन्यवाद, Vivek Singh। आपका दिन शुभ हो।",
                lang="hi",
                asr_conf=0.95,
            ),
            Turn(
                turn_id=1,
                speaker=Speaker.CUSTOMER,
                start_s=8.5,
                end_s=12.0,
                text="जी ठीक है।",
                lang="hi",
                asr_conf=0.95,
            ),
        ],
        outcome=Outcome(type="callback"),
    )

    in_dir = tmp_path / "calls_only"
    out_dir = tmp_path / "out_only"
    dump_calls_jsonl([call_hinglish, call_hindi_danda], in_dir)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        sources_path=sources_db,
        workers=2,
        markdown_mode="all",
    )
    assert len(reports) == 2

    forbidden_tokens = ("Ramesh Rao", "Ramesh", "Rao", "Vivek Singh", "Vivek", "Singh")
    surfaces: list[tuple[str, str]] = [
        (f"judge_input[{idx}]", txt) for idx, txt in enumerate(captured_judge_texts)
    ]

    for cid in ("P8-NAME-01", "P8-NAME-02"):
        md_text = (out_dir / "reports" / f"{cid}.md").read_text(encoding="utf-8")
        assert "<CUSTOMER>" in md_text
        surfaces.append((f"md:{cid}", md_text))

        cli_res = CliRunner().invoke(app, ["report", cid, "--out", str(out_dir)])
        assert cli_res.exit_code == 0, cli_res.output
        assert "<CUSTOMER>" in cli_res.output
        surfaces.append((f"cli:{cid}", cli_res.output))

        for data_dir_cand in (None, out_dir, in_dir):
            dd = load_call_drilldown(out_dir / "vaudit.db", cid, data_dir=data_dir_cand)
            assert dd is not None
            dd_json = json.dumps(dd)
            assert "<CUSTOMER>" in dd_json
            surfaces.append((f"drilldown:{cid}:data_dir={data_dir_cand}", dd_json))

    alerts_file = out_dir / "alerts.jsonl"
    if alerts_file.is_file():
        surfaces.append(("alerts.jsonl", alerts_file.read_text(encoding="utf-8")))

    with sqlite3.connect(out_dir / "vaudit.db") as conn:
        for row in conn.execute("SELECT report FROM reports").fetchall():
            surfaces.append(("sqlite:reports.report", str(row[0])))
        for row in conn.execute("SELECT message FROM alerts").fetchall():
            surfaces.append(("sqlite:alerts.message", str(row[0])))

    for surface_name, text in surfaces:
        for tok in forbidden_tokens:
            assert not re.search(
                rf"(?<![A-Za-z0-9_]){re.escape(tok)}(?![A-Za-z0-9_])",
                text,
                re.IGNORECASE,
            ), f"Raw customer name token {tok!r} leaked in {surface_name}"
