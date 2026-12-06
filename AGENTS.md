# Project Agent Rules (VAudit)

## 1. Mandatory Activity Logging (`docs_prv/docs_agents/`)
- **Onboard first:** On spawn, read `docs_prv/docs_agents/STATE.md`, the last ~30 lines of `docs_prv/docs_agents/LOG.txt`, and any relevant `HANDOFF_*.md`. Immediately append a `SYNC` or `CLAIM` line to `LOG.txt` before acting.
- **Log every activity:** Append one line to `docs_prv/docs_agents/LOG.txt` for every file add/edit/delete, config change, test/bench run, decision, blocker, AI mistake, handoff, or completion. Never rewrite history in `LOG.txt`.
- **Maintain live state:** Update `docs_prv/docs_agents/STATE.md` in place whenever a task status, milestone, gate, or blocker changes.
- **Complex handoffs:** For mid-flight pauses or blockers that do not fit in one log line, write a telegraphic `docs_prv/docs_agents/HANDOFF_<target>.md` with keys `CTX:`, `DONE:`, `NEXT:`, `FILES:`, `WARN:`.

## 2. Compact Verbset & Token Discipline
All entries in `LOG.txt` MUST use this single-line pipe-delimited format:
`TS|AG|VERB|TGT|ST|MSG`

- **TS:** UTC ISO minute (`YYYY-MM-DDTHH:MMZ`).
- **AG:** `INT` (integrator), `AG-A`..`AG-E` (lane agents), or `AG-<short>`.
- **VERB:**
  - Coordination: `INIT`, `SYNC`, `CLAIM`, `HAND`, `DONE`, `DROP`
  - Changes: `ADD`, `EDIT`, `DEL`, `CFG`, `MERGE`
  - Verification/Issues: `TEST`, `BENCH`, `FIX`, `WARN`, `BLK`, `UNBLK`, `DEC`
- **TGT:** `WSx.y`, `Mx`, `P1..P11`, `V1..V10`, `J1..J4`, `A1..I3`, or relative file/dir path.
- **ST:** `OK`, `WIP`, `PASS`, `FAIL`, `WAIT`, `SKIP`.
- **MSG (<= 12 words):** Telegraphic only. Drop articles/filler. Use `+` (added), `-` (removed), `~` (modified), `->` (result/cause), counts/paths/hashes only. Never paste diffs or raw test output.
- **AI mistakes:** Tag `WARN` lines with `[AI-ERR]` so `docs/AI_USAGE_LOG.md` can be compiled directly from `LOG.txt`.

## 3. References
- Full verbset & examples: `docs_prv/docs_agents/VOCAB.md`
- Project spec & plan: `docs_prv/AI_VA_S_IV_spec.md`, `docs_prv/AI_VA_S_IV_dev_plan.md`, `docs_prv/AI_VA_S_IV_work_breakdown.md`
