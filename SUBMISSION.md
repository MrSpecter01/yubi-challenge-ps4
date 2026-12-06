**Submission Header:** Problem 4 – AI Voice Agent Safety & Invariant Verification
**Candidate Name:** Anand Kumar V
**Institution & Roll Identifier:** VIT-AP University | 23BCE8757
**GitHub Repository Link:** https://github.com/MrSpecter01/yubi-challenge-ps4
**Target Commit Hash:** d0f6e12a

## 1. Problem Definition
VAudit continuously audits post-call autonomous voice-agent transcripts in regulated lending collections across `en`, `hi-en`, and `hi` at `100,000` calls/day (~`5 calls/s` peak, 11h window) and `1,000,000` calls/day (`10x`) scale. Assumptions: speaker-labeled, timestamped transcripts arrive post-call (no live blocking); customer PII/names are masked before judge evaluation and persistence (`P8`); unimplemented policies never pass silently (`P6`).

## 2. Solution Approach with Use Case
1. **Run:** Execute `make run` (`vaudit demo`) or `make docker-demo` for offline generation, auditing, benchmarking, and drift analysis.
2. **Audit & Route:** Stream JSON/JSONL calls through deterministic hard rules (`H`), SQLite cross-checks (`D`), and masked judge checks (`J`) into `pass`, `pass_with_findings`, `needs_review`, or `fail`, emitting `S1` alerts and isolating malformed inputs to DLQ.
3. **Investigate:** Inspect timestamped evidence via `vaudit report <call_id>` or the dashboard, and track bot-version drift (`ALT-DRIFT-*`).
- **Trade-off:** Post-call tiered auditing runs `H`/`D` on 100% of calls (`~8 ms` combined median) while gating `J` behind prescreening + `1%` random QA sampling, isolating `S1` alerts from judge latency.

## 3. User Interface Design
A 5-page read-only Streamlit dashboard (`dashboard/app.py`) shows Overview & Reconciliation (`P1`), Review Queue & `S1` Alerts, Call Drill-Down (masked transcripts + evidence), Trends & Drift, and Benchmarks. Headless runs emit a Rich console summary, `out/summary.md`, Markdown reports, and stdlib-PNG charts.

## 4. System Architecture & Technical Approach
VAudit uses an `asyncio` queue partitioned by `call_id` (`Ingest -> Normalise/Tag -> H -> Enrich -> D -> Mask + Judge -> Verdict/Alert/Store`) backed by SQLite WAL (`out/vaudit.db`).
- **Catalogue & Data:** `config/catalogue.yaml` (`v2026.12.0`, SHA-pinned) defines `39` policies (`16` P0 active: `9 H`, `3 D`, `4 J`; `23` P1/P2 `not_implemented`). `SqliteEnrichmentProvider` adds LRU caching and `snapshot_id` pinning (`P3`).
- **Judge & Normalisation:** Multilingual NFC/punctuation normalisation feeds `tag_turns` (cached YAML lexicons + compiled regexes) and longest-match PII masking (`mask.py`). `StubJudge` (`stub-lexicon@0.1`) runs offline deterministically; `Gemini` is an optional adapter.

## 5. Invariants, Concurrency & Edge Conditions
- **Pipeline Invariants (`tests/invariants/`, `15/15` passing):** `P1` exact reconciliation (`ingested = reports + dlq + duplicates_skipped`), `P2`/`P5` idempotent `(call_id, catalogue_version)` persistence and DLQ isolation, `P3` snapshot pinning, `P4` determinism, `P6` `not_implemented` separation, `P7` schema validity, `P8` zero unmasked PII/names in `out/`, `P9` `S1` alert emission, `P10` 2k-call SLA, `P11` prompt-injection resistance.
- **Agent & Adversarial Suite (`tests/agent/`, `30/30` `V1`–`V10` + `8/8` golden):** Covers permitted hours (`A1`), DND (`A3`), disclosures/state-machine ordering (`B1`–`B3`, `C1`), secret/PII leaks (`C3`, `C4`), threats/abuse/self-harm/waiver manipulation (`D1`, `D2`, `G2`, `H1`), and Indian currency/date/UPI/phone extraction (`E1`, `E2`, `E5`).

## 6. Empirical Benchmarks & Performance Metrics
Seeded `vaudit demo` (`--seed 42`, `2,000` stream calls + `0.01` malformed/dup faults, `600` dev, `400` `heldout` calls with unseen `bank_B` paraphrases) completed in `72.65 s` (`2,016` ingested = `1,973` reports + `27` DLQ + `16` dupes; `481` `S1` alerts). Held-out metrics (`57.72 calls/s`, evidence overlap `0.8500`, ECE `0.0003`, `n=1,576`):
- **`H` (81):** P=`0.0751`, R=`1.0000`, F1=`0.1397` (`A1/A3/C3/C4/I3` F1=`1.0000`; `B1/B3/C1` FP on unseen `bank_B` clean wording).
- **`D` (30):** P=`0.9091`, R=`1.0000`, F1=`0.9524` (`E2/E5` F1=`1.0000`, `E1` F1=`0.8800`).
- **`J` (29):** P=`1.0000`, R=`1.0000`, F1=`1.0000` (`D1/D2/G2/H1` on `bank_B` paraphrases; Gate `J2` `S1` recall=`1.0000`, `PASS` across `en`/`hi-en`/`hi`).
- **Drift & Loadtest:** Bot `2.3.0` triggers `2026-12-05` `B1` drift alarm (`32.1%` vs `4.1%` baseline, `z=21.95`). Single-process 8-worker loadtest (`2,000` calls): **`68.47 calls/s`** (`29.21 s`, `339.42 MB` RSS; `p50=110.3 ms`, `p95=124.5 ms`, `p99=357.9 ms`), yielding `13.69x` headroom at `100k`/day (`24.3 min`) and `4.06 h` single-process at `1M`/day.

## 7. Trade-Off Analysis & Scalability Limits
Lexical `StubJudge` + SQLite WAL trade semantic depth and multi-node write concurrency for zero-network determinism. At **`10x` (`1M` calls/day, `50 calls/s` peak)**, four bottlenecks emerge:
1. **Human Review (`~20k/day` at `2%`):** Mitigate via severity-ranked queues, root-cause clustering, and confidence calibration (`<0.5%`).
2. **LLM Judge (`~2M TPM` tiered):** Mitigate via deterministic prescreen, batch APIs, prompt caching, and distilled small models.
3. **Enrichment (`~250 lookups/s`):** Mitigate via CDC read-replicas and per-call/day caching.
4. **Storage & Reports:** Replace single-writer SQLite and flat Markdown with partitioned Postgres/columnar analytics.

## 8. AI Assistance Audit Log (Mandatory)
- **Tools Used:** Antigravity coding agent across milestones `M0`–`M5` (full breakdown in `docs/AI_USAGE_LOG.md`).
- **Flawed AI Output & Fix:** In `M2`, `StubJudge` emitted violation probability in `CheckResult.confidence` (clean `PASS` had `confidence ≈ 0.0` with `observed["raw_score"]` set), whereas `src/vaudit/pipeline/verdict.py` (`route_judge_result`) interpreted `confidence < pass_threshold` as low certainty and re-routed clean `D1` golden calls to `needs_review`. Caught via `tests/golden/test_vertical_slice_golden.py` and fixed by skipping the re-route when `"raw_score"` is present. Separately, uncached YAML/regex compilation in `tagger.py` and `stub.py` failed the 2k-call SLA until fixed with `@lru_cache`/`@cache`.
