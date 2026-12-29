# Performance & Cost Budget (issue #96)

Free tier only. Every number below is labelled **measured** (with its
source) or **estimate** (with its arithmetic). Nothing here is a
production latency claim. The live store switched to Prisma
Postgres on 2026-12-29 (Neon transfer allowance exhausted; see
`DB_ALTERNATIVES_100.md`); live query latency is still not
measured as a benchmark.

## Latency

| Path | Number | Kind |
|---|---|---|
| Query, local doubles (TestClient + SQLite, 45 golden cases) | mean ≈12.7 ms, p95 ≈20.1 ms | measured, `docs/evaluation/PHASE4_EVALUATION_92.md` — pipeline mechanism, not production |
| First visit after idle (Render free spin-down ~15 min) | up to ~1 minute wake | documented platform behaviour; UI shows the waking state (#96) instead of hiding it |
| Large ingestion, 600 chunks | ≈5.5 min to stored | measured live 2026-12-27 (Phase 2b proof); pacer-bound, see below |
| Live query latency (Gemini + Prisma) | **not measured** | measure via the per-query observability log (`retrieval/generation/total` split, issue #92) before quoting any number |

## Transfer / operations (Prisma Postgres free: 200,000 SQL operations/month, unmetered transfer)

Prisma meters operations, not bytes: the 2026-12-29 switch-day
smoke + injection proof used **55 of 200,000** operations and
0.00/2 GiB storage. The byte estimates below (from the Neon-era
audit) still describe fetch sizes and why bounded fetches matter.

From `docs/evaluation/TRANSFER_AUDIT_88.md` (estimates, arithmetic there):

| Operation | Transfer |
|---|---|
| One search | ≈5–50 KB |
| Broad question (≤6 sections) | ≈30–300 KB |
| Document list / `/ready` | negligible (KB / `SELECT 1`) |
| Ingestion writes | ≈40 KB per chunk (≈24 MB per 600-chunk document) — now the largest item |
| Smoke test run | 3 searches + 1 tiny upload ≈ well under 1 MB |

Budget: at roughly 20–25 operations per question, 200,000
operations ≈ **8,000–10,000 questions/month** (broad questions
cost more). Bulk re-ingestion and status polling are the items to
keep deliberate.

## Gemini calls per question type (from code)

Embedding requests batch ≤100 texts; the ingestion pacer allows
≤100 embedded items/minute process-wide.

| Question type | Embedding calls | Generation calls |
|---|---|---|
| Specific, answered | 1 | 1 |
| Absent, below evidence gate | 1 | 0 (decline never calls generation) |
| Absent, above gate (model not-found / verification fail) | 1 | 1 |
| Compound (≤4 parts) | 1 per part | 0 or 1 total — supported parts merge into one prompt/call |
| Broad (≤6 documents) | ≤6 | ≤6 (not-found sections are server-written) |
| Topic-less guidance | 0 | 0 |
| Ingestion | ⌈chunks / 100⌉ requests, paced 100 items/min | 0 |

Query-path embedding is not paced (the pacer bounds ingestion
only), so question bursts hit Gemini quota directly.

Per-query call counts are logged (observability, #92) — that log, not
this table, is the source of truth for any specific request.

## Which free ceiling binds first?

1. **Gemini free quota** (per-minute/daily requests) — binds first for
   question volume; a broad question costs up to 12 calls.
2. **Prisma operations 200,000/month** — binds via bulk ingestion,
   polling, or a regression to corpus-sized fetches (the #88
   failure mode; bounded-fetch tests guard it).
3. **Render free** — spin-down cold starts and single-instance limits;
   a UX honesty issue (#96 waking state), not a throughput ceiling at
   demo scale.
4. **Prisma storage/compute** — 2 GiB free storage; demo-scale
   corpus is far below it. Ranking scans are O(corpus) inside
   Postgres per query, so compute grows with library size.

## Owner-checkable alert thresholds

Check these in the Prisma / Render / Google AI Studio consoles; no
secrets need to leave those pages.

| Signal | Threshold | Action |
|---|---|---|
| Prisma operations used | >50% before mid-period | find the burner (audit doc has the method); check polling/ingestion |
| Prisma operations used | >80% | stop evaluation/calibration runs until the period resets; smoke test only |
| Gemini 429s in Render logs | repeated, not one-off | spread evaluation runs out; check for a retry loop |
| Smoke test | any FAIL | runbook playbook in `POST_DEPLOY_SMOKE.md`; trust-check FAILs block further merges |
| Cold start | waking panel routinely >90s | Render incident or deploy loop — check deploy history |
