# AI Usage Log (VAudit POC/MVP)

Compiled from the project integration history and milestone verification records (`M0`–`M5`).

## Summary by Milestone & Workstream

| Date (UTC) | Milestone / WS | Agent / Lane | Tool / Model | Deliverables Generated | Human / Integrator Edits & Decisions | Verification |
|---|---|---|---|---|---|---|
| 2026-12-04 | `M0` (`WS0.1`–`WS0.6`) | `INT` | Antigravity coding agent | `pyproject.toml`, `Makefile`, `requirements.lock`, `src/vaudit/contracts/models.py`, 14 `schemas/*.json`, `config/catalogue.yaml` (39 policies), `config/run.yaml`, `data/golden/` (8 calls + expected), `checks/base.py`, `checks/registry.py`, 10 lexicon YAMLs, `normalise/tagger.py` | Applied POC/MVP framing in dev plan & WBS; decoupled `sources_schema.sql`; parallelized `WS1` at `M0` | `make check`: ruff clean + `13/13` unit/golden tests |
| 2026-12-04 | `M1` (`WS5.0`) | `AG-E` | Antigravity coding agent | Vertical slice: `src/vaudit/checks` (`A1`, `E1`, `D1`), `pipeline/verdict.py`, `pipeline/runner.py`, `store/db.py` (WAL SQLite), `report/markdown.py`, `run`/`report` CLI | None beyond contract alignment | `make check`: ruff clean + `20/20` unit/golden tests |
| 2026-12-04 | `M2` (`WS1.1`–`WS1.4`) | `AG-A` | Antigravity coding agent | Synthetic entities, `bank_A`/`bank_B` phrase composers, 16 P0 violation injectors, 7-day drift stream (`2.3.0` B1 regression on day 5), unit tests | Rebased on `M0` `master` | `make check`: ruff clean + `115/115` tests; `0.82s` dataset gen |
| 2026-12-04 | `M2` (`WS2.1`–`WS2.5`) | `AG-B` | Antigravity coding agent | Hard checks (`A1`, `A3`, `B1`–`B3`, `C1`, `C3`, `C4`, `I3`), NFC/punct normalisation, speaker-aware `tag_turns`, 5 WS2 lexicons, `V1`/`V2`/`V4`/`V5`/`V9`/`I3` fixtures | Approved `Option A` to update `tests/unit/test_lexicons.py` from Phase 0 empty-tag skeleton to populated tag assertions | `make check` (`122/122`) + `144/144` full tests |
| 2026-12-04 | `M2` (`WS3.1`–`WS3.4`) | `AG-C` | Antigravity coding agent | `src/vaudit/enrich/` (`SqliteEnrichmentProvider`, `JsonEnrichmentProvider`, LRU cache), Indian amount/date extractors (60 cases), `E1`/`E2`/`E5` checks, `official_channels.yaml`, `authority_matrix.yaml` | None | `make check` (`122/122`) + `71/71` `tests/agent/data` |
| 2026-12-04 | `M2` (`WS4.1`–`WS4.5`) | `AG-D` | Antigravity coding agent | Longest-match PII masking (`src/vaudit/normalise/mask.py`), `StubJudge` (`D1`, `D2`, `G2`, `H1`), threshold routing, 5 WS4 lexicons with negation guards, adversarial `P11` tests | None (later fixed at `M3` for `verdict.py` interaction — see below) | `make check` (`122/122`) + `294/294` full tests |
| 2026-12-04 | `M2` (`WS5.1`–`WS5.6`) | `AG-E` | Antigravity coding agent | Partitioned async queue, DLQ & fault injection, idempotent `insert_report`, `S1` alert sink, `generate`/`run` CLI, 2k-call determinism tests | Fixed `test_alerts_and_review.py` to derive expected `S1` calls dynamically after `WS2` hard checks merged | `make check` (`150/150`) + `243/243` tests |
| 2026-12-05 | `M3` (`WS6.1`–`WS6.4`) | `AG-WS6` | Antigravity coding agent | `src/vaudit/monitor/` (`aggregates.py`, `drift.py`), `src/vaudit/report/` (`console.py`, `static.py`, `charts.py` with stdlib zlib PNG fallback), 5-page Streamlit `dashboard/` | Logged `WARN` on pre-existing `test_vertical_slice_golden.py` failure from `M2` | ruff clean; `9/9` monitor, `156/156` unit, `172/172` agent+adv |
| 2026-12-05 | `M3` (`WS7.1`–`WS7.6`) | `AG-WS7` | Antigravity coding agent | `src/vaudit/bench/` (`benchmark.py`, `loadtest.py`), `P1`–`P11` invariant suite (`tests/invariants/`), `V1`–`V10` matrix (`tests/agent/test_v_matrix.py`), `bench`/`loadtest` CLI | Logged `WARN` on `test_vertical_slice_golden` and `test_2000_calls_sla` on `master` | ruff clean; `30/30` V-matrix; `14/14` invariants (`48.82s`) |
| 2026-12-05 | `M3` (Integration Fix) | `INT` | Antigravity coding agent | Fixed `verdict.py` `StubJudge` routing mismatch; added `@lru_cache` / `@cache` to `tagger.py` & `stub.py` | Root-caused and patched cross-lane `WS4`/`WS5` interaction and `2000`-call SLA regression | `make check` (`159/159`, `73.2s`); `make test` (`375/375`, `97.5s`) |
| 2026-12-05 | `M4`–`M5` (`WS8.1`–`WS8.5`) | `AG-WS8` | Antigravity coding agent | `vaudit demo` CLI, multi-stage `Dockerfile`, `scripts/wordcount.py`, `README.md`, `SUBMISSION.md`, `docs/AI_USAGE_LOG.md`, `docs/DEMO_SCRIPT.md`, `tests/unit/test_demo_and_docs.py` | Verified word count (`<= 800`), timed demo run in `/tmp`, Docker verification | `ruff check`, `wordcount.py`, `make check`, `make test` |

## Instances Where the AI Was Wrong (and How Caught)

1. **`StubJudge` vs `route_judge_result` J-confidence semantic mismatch (`WS4`/`WS5`, caught at `M3`)**
   - **What went wrong:** In `WS4`, `StubJudge` emitted calibrated *violation probability* in `CheckResult.confidence` (so a clean `PASS` call had `confidence ≈ 0.0`, and `observed["raw_score"]` was populated after `route_score()`). Meanwhile, `WS5`'s `src/vaudit/pipeline/verdict.py` (`route_judge_result`) interpreted `confidence < pass_threshold` as *low certainty* and re-routed `PASS` results to `NEEDS_REVIEW`.
   - **How caught:** `WS6` and `WS7` runs surfaced `tests/golden/test_vertical_slice_golden.py` failing on `master` because clean golden `D1` checks flipped from `pass` to `needs_review`.
   - **Fix (`d6a150d`):** Updated `route_judge_result` in `src/vaudit/pipeline/verdict.py` to skip the `PASS -> NEEDS_REVIEW` re-route when `"raw_score"` is already present in `result.observed` (indicating a calibrated violation-probability judge already routed via `route_score()`).

2. **Uncached YAML lexicon parsing and regex compilation failing the 2,000-call SLA (`WS2`/`WS4`, caught at `M3`)**
   - **What went wrong:** `load_lexicon()`, `_phrase_in_norm()` in `src/vaudit/normalise/tagger.py`, and `_compile_term_pattern()` / `resolve_lexicon_path()` in `src/vaudit/checks/judge/stub.py` re-read YAML files from disk and re-compiled regexes on every turn/call instead of caching across calls.
   - **How caught:** `WS7`'s `make check` run flagged `test_2000_calls_sla` failing the pipeline throughput SLA on `master`.
   - **Fix (`d6a150d`):** Added `@lru_cache` (keyed by resolved path, `mtime_ns`, and file size) on `_load_lexicon_cached` and `resolve_lexicon_path`, plus `@cache` on `_compile_norm_phrase_pattern` and `_compile_term_pattern`, bringing a 2x 2,000-call determinism run down to `35.61s`.

3. **Hardcoded `S1` call expectations after `WS2` merge (`WS5`, caught at `M2`)**
   - **What went wrong:** `tests/unit/pipeline/test_alerts_and_review.py` initially hardcoded expected `S1` alerts assuming only `M1` checks (`A1`, `E1`, `D1`) were active. Once `WS2` added `A3`, `B3`, `C3`, `C4`, and `I3`, golden calls triggered additional `S1` findings.
   - **How caught:** `AG-E` ran `make test` post-merge and observed mismatches in `test_alerts_and_review.py`.
   - **Fix:** Updated the test to compute expected `S1` findings dynamically from the active catalogue checks.
