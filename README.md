# VAudit — AI Voice Agent Safety & Invariant Verification (POC/MVP)

VAudit is an offline-first, deterministic post-call auditing pipeline for regulated AI voice agents (collections & servicing across English, Hinglish `hi-en`, and Hindi `hi`). It validates call transcripts against a versioned 39-policy YAML catalogue, cross-checks spoken amounts/dates/payment channels against SQLite customer & loan records, masks PII prior to judgement checks, routes verdicts and `S1` alerts idempotently, and monitors daily drift across bot releases.

## Architecture

```mermaid
flowchart LR
    IN["Call JSON/JSONL Stream"] --> VAL["Ingest & Validate"]
    VAL -->|malformed| DLQ["Dead-Letter Queue (DLQ)"]
    VAL -->|valid| NORM["Normalise & Tag Turns"]
    NORM --> HARD["Hard Rules (H: A1,A3,B1-B3,C1,C3,C4,I3)"]
    NORM --> ENR["Enrichment (SQLite sources.db)"]
    ENR --> DATA["Data Cross-Checks (D: E1,E2,E5)"]
    NORM --> MASK["PII Masking (P8)"]
    MASK --> JUDGE["Tiered Judge (Stub / Gemini: D1,D2,G2,H1)"]
    HARD --> VER["Verdict Router & Report Builder"]
    DATA --> VER
    JUDGE --> VER
    VER --> DB["SQLite WAL Store (vaudit.db)"]
    VER --> ALERTS["S1 Alerts & Review Queue"]
    DB --> MON["Daily Aggregates & Drift Detector"]
    DB --> UI["Console / Static Summary / Streamlit Dashboard"]
```

## Quick Start

### 1. Local Setup (Python 3.11+)

```bash
uv venv .venv --python 3.11
source .venv/bin/activate
uv pip install -e ".[dev]"
```

Fallback if `uv` is not installed: `python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`.

### 2. Run the Full Offline Demo

Generates a seeded 7-day dataset (`2,000` stream calls, `600` dev, `400` held-out), runs the async pipeline with fault injection, executes the held-out benchmark and throughput loadtest, detects bot `2.3.0` `B1` drift, and writes `out/summary.md` + `out/charts/*.png`:

```bash
make run
# equivalent CLI / target:
vaudit demo
make demo
```

Skip benchmarks for a fast stream-only pass (`--no-bench`) or include the invariant test subset (`--with-invariants`):

```bash
vaudit demo --no-bench
vaudit demo --with-invariants
```

### 3. Inspect Reports & Dashboard

```bash
# Render a single call's Markdown report
vaudit report STR-01-000244 --out out

# Launch the 5-page Streamlit dashboard (optional `dashboard` extra)
uv pip install -e ".[dashboard]"   # or ".[dev,dashboard]"
make dashboard
```

### 4. Docker Offline Run

Build and run the multi-stage container (zero network required after build):

```bash
make docker-demo
# Equivalent to:
# docker build -t vaudit . && docker run --rm -v "$PWD/out:/app/out" vaudit
```

### 5. Verification & CLI Reference

```bash
make check          # ruff lint + unit & golden tests
make test           # full test suite (unit, golden, agent, adversarial, invariants)
python3 scripts/wordcount.py SUBMISSION.md
```

| Command | Purpose |
|---|---|
| `vaudit generate --calls 2000 --days 7 --seed 42` | Generate `data/{stream,dev,heldout}` and `data/sources.db` |
| `vaudit run --input data/stream --workers 8 --faults malformed=0.01,dup=0.01` | Audit calls into `out/vaudit.db` |
| `vaudit bench --split heldout` | Evaluate held-out P/R/F1, language slices, ECE, and Gate J2 |
| `vaudit loadtest --calls 100000 --procs 4` | Measure multi-process throughput and stage latencies |
| `vaudit report <call_id> --out out` | Render Markdown report for an audited call |
| `vaudit demo` | End-to-end offline demo (`generate -> run -> bench -> drift -> summary`) |

## Repository Map

- [`src/vaudit/`](src/vaudit/): Core package (`cli.py`, `contracts/`, `catalogue/`, `ingest/`, `normalise/`, `enrich/`, `checks/`, `pipeline/`, `store/`, `monitor/`, `report/`, `synth/`, `bench/`).
- [`SUBMISSION.md`](SUBMISSION.md): Required 8-section technical write-up (`<= 800` words).
- [`config/`](config/): `catalogue.yaml` (39 policies), `run.yaml`, `official_channels.yaml`, `authority_matrix.yaml`, and 10 multilingual `lexicons/*.yaml`.
- [`dashboard/`](dashboard/): 5-page read-only Streamlit dashboard (`app.py`, `data.py`).
- [`data/golden/`](data/golden/): Checked-in golden fixtures (`G01`–`G08`) and expected outputs.
- [`schemas/`](schemas/): Exported JSON Schemas for contracts.
- [`scripts/`](scripts/): `export_schemas.py` and `wordcount.py`.
- [`tests/`](tests/): `unit/`, `golden/`, `agent/`, `adversarial/`, and `invariants/` (`P1`–`P11`).
- [`docs/`](docs/): [`AI_USAGE_LOG.md`](docs/AI_USAGE_LOG.md), [`DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md).
- [`Dockerfile`](Dockerfile), [`Makefile`](Makefile), [`pyproject.toml`](pyproject.toml), [`requirements.lock`](requirements.lock).
