# GroundTruth

GroundTruth is a trustworthy evidence-grounded document QA system. It allows users to query document collections and receive answers strongly grounded in retrieved evidence with clear citations, while abstaining from answering unsupported queries.

**Live demo:** https://groundtruth-nf8i.onrender.com

## Project State

**Current Phase:** Phases 0–7 build slices merged (see the phase
evidence table in `docs/release/PORTFOLIO_PACK.md`); Phase 7a
release pack (issue #98) adds the landing receipt demo and honest
limitations. First audience: students/researchers.
Measured results: `docs/release/LIMITATIONS.md` (method, sample
sizes, doubles vs live kept separate). Final verification report:
`docs/release/FINAL_VERIFICATION.md`. First audience and the
5-user test plan: `docs/release/FIRST_AUDIENCE_AND_USER_TESTS.md`.
The older `docs/portfolio/GT7_PORTFOLIO_PACK.md` is kept as history
(production-debugging story GT-8…GT-11); its numbers are superseded.

**Current Status:** Deployed on Render (free tier) + Prisma
Postgres (free tier, Singapore; switched live 2026-12-29 after the
Neon store's monthly transfer allowance was exhausted — Neon left
untouched as rollback) + Gemini free tier. Live-proven 2026-12-29:
synthetic smoke script (all 7 checks), injection proof, desktop
three-zone UI in both themes, Google sign-in with
private-workspace isolation (consent screen In production — any
Google account can sign in; public privacy policy at `/privacy`),
immediate sign-out clearing, and a Prisma point-in-time-restore
backup drill. Remaining gates: the owner's real-phone UI verdict
and a 5-user test with students/researchers (no real-user results
yet) — marked pending in `docs/release/FINAL_VERIFICATION.md`,
not claimed as done.

**PDF loves me (issues #108/#110/#112/#114/#116, slices 8a–8e):**
`/pdf-loves-me` adds everyday PDF tools — merge, split/extract,
remove, organize, rotate, image to PDF, PDF to JPG, page numbers,
watermark, crop, edit, sign, redact, fill forms, compare, extract
text/Markdown, metadata, scan, copy pages, OCR (English/Hindi,
searchable PDF + text) — running entirely in the visitor's browser
with vendored open-source libraries (pdf-lib, PDF.js,
Tesseract.js); files picked there never upload. Secure/optimize
tools (protect with AES-256, unlock, compress, repair, PDF/A-style,
web to PDF) and Office/HTML conversions (Word/Excel/PowerPoint
both ways, Office to PDF, HTML to PDF; basic fidelity — text and
structure kept, exact layout not) run on the server with pikepdf +
Pillow + python-docx/openpyxl/python-pptx/ReportLab, are labelled
as uploading in the UI, and process files in memory only — never
stored or logged. PDF to Word/Excel (OCR) run OCR in the browser
and upload only the extracted text. Slice 8e adds the AI
Summarizer (page-referenced structured summary, refs validated)
and Translate PDF (12 languages, page-by-page) — the PDF stays in
the browser, only extracted/pasted text goes to GroundTruth and
Gemini, not stored or logged, capped at 60 pages/60,000 characters
on the shared free quota — plus workflow chaining ("Use in
another tool" on any PDF result, and a 2–4 step Workflow builder
with per-step status and stop-on-error), tool search/categories,
and a final parity audit in `docs/PDF_LOVES_ME_PARITY.md` with
honest gaps (no certified PDF/A, no exact Office layout, no
cryptographic signature or signature requests).

The project is governed strictly by the following baseline documents:
- `PRODUCT.md`: The definition of the product, user requirements, and scope.
- `REQUIREMENTS.md`: The mandatory, functional, non-functional, and data constraints.
- `ARCHITECTURE.md`: The system modular architecture and flow.
- `TECHNOLOGY.md`: The approved implementation technologies and constraints.
- `EVALUATION.md`: The measurement framework for quality and requirements.
- `THREAT_MODEL.md`: Security boundaries and adversarial defense mechanisms.
- `DEVELOPMENT.md`: Engineering workflow, autonomous agent boundaries, and the checkpoint system.
Phase 0 implementation establishes the execution substrate and repository baseline. The repository intentionally avoids claiming measured retrieval, grounding, citation, security, latency, or quality results until tests/benchmarks have actually produced them.

## Architecture

One modular FastAPI application, one Postgres database, one-page vanilla UI.
The request path is deliberately linear so every answer keeps an explainable
lineage back to source evidence:

```
PDF upload
  → extract text per page (pypdf), keep page lineage on every chunk
  → chunk (line-based, split on long lines) with content-hash idempotency
  → embed (Gemini, batched at ≤100 inputs per request)
  → Postgres + pgvector (documents → versions → chunks → embeddings)
  → question
  → hybrid retrieval: dense cosine + term-count lexical, fused with
    reciprocal rank fusion (k=60)
  → dense-cosine abstention gate: the best dense score must clear 0.35
    (env GT_MIN_EVIDENCE_SCORE) before any evidence is returned — lexical
    matches alone can never override a failing dense score
  → grounded generation: evidence is passed as labelled DATA blocks, never
    as instructions
  → pure citation verification: every citation in the draft answer must
    resolve to a chunk in the returned evidence, or the answer is withheld
    and the user gets an honest abstention instead
  → one-page UI (vanilla JS, textContent-only rendering)
```

Large documents take a different ingestion path: uploads over 100 chunks
stage every chunk row in Postgres, return `202` plus an ingestion job, and
a background worker embeds the missing slices (≤100 chunks each) under one
process-wide quota pacer shared by all workers (≤100 embedded items per
60s across ingestion workers, matching the Gemini free-tier limit; retries book
quota too). Transient provider failures (429/5xx/transport) retry with
backoff. Processing and failed documents are excluded from retrieval and
listed labelled as processing/failed, never as stored. If the service
restarts mid-ingestion, startup recovery marks the job honestly
interrupted and keeps the staged chunks + completed slices: **Retry**
(`POST /api/v1/documents/{id}/ingestion/retry`, also a button in the
library) or a re-upload resumes only the missing slices — completed work
is never re-embedded. Retry is atomic (one worker), capped per job and
cooled down, since the demo has no login. See GT-11 (issue #49) and
issue #82.

### Ingestion states and size policy (issue #80)

No silent failures: every upload ends in an explicit state. Size policy:
PDF only, at most **25 MB** (declared-oversized bodies rejected before multipart
parsing; the handler read is capped as bytes arrive), at most
**2,000 pages** (checked before text extraction) and at most
**10,000 passages**; over 100 chunks
ingests asynchronously as above. Upload responses carry a stable `state`
plus a plain-words `reason`; the document list carries `status`
(`stored` / `processing` / `failed`), a plain `reason` for non-stored
rows, and extraction proof (`pages`, `pages_with_text`, `chunk_count`).

| State | Meaning |
|---|---|
| `stored` / `duplicate` | Searchable; a duplicate (same extracted text) writes nothing and says so |
| `processing` / `failed` (list) | Job running or failed/interrupted; not searchable. Failed rows carry `retryable` when staged chunks allow Retry-resume, else re-upload to retry |
| `unsupported_type` / `not_a_pdf` | Not a PDF upload / no PDF header in the bytes |
| `empty_file` | 0 bytes |
| `file_too_large` / `too_many_pages` / `too_many_chunks` | Over the 25 MB / 2,000-page / 10,000-passage policy |
| `malformed_pdf` / `encrypted_pdf` | Damaged PDF / password-protected PDF |
| `no_extractable_text` | Scanned or image-only PDF: **OCR is deferred by decision** until a real corpus needs it |
| `no_searchable_text` | Text found, but none storable as searchable passages (e.g. headings only) |

Rejected files are not persisted — the state is reported synchronously to
the uploader, so no junk rows accumulate in the library and no cleanup is
needed. Parser/provider error internals are logged server-side, never
echoed in reasons.

## Design decisions and trade-offs

- **Chunking rationale.** Chunks are small, page-anchored text units produced
  from PDF text lines (long lines split), not fixed-size windows. Small
  chunks keep citations precise — a citation points at one claim-sized unit
  on a known page — at the cost of more embedding calls per document, which
  is exactly what the free-tier quota then constrains. The trade-off is
  deliberate: citation precision over ingestion throughput.
- **Hybrid retrieval, not vector-only.** Dense retrieval catches paraphrase;
  lexical retrieval catches exact terms, codes, and names. RRF fusion (k=60)
  combines the two rankings without a tuned weighting scheme. Cost: two
  retrieval passes and a fusion step per query; benefit: neither signal
  alone decides what counts as evidence.
- **The 0.35 abstention threshold.** The gate exists because a question can
  share words with a chunk while being about something else entirely, and
  answering from it would be fabrication with citations attached. 0.35 was
  chosen from a threshold sweep on the GT-5 golden dataset
  (`docs/evaluation/GT5_EVALUATION_REPORT.md`): it is the lowest threshold
  at which abstention accuracy on unanswerable cases reached 100% while
  answered-rate on answerable cases stayed at 100%. Honest caveat: that
  sweep ran against deterministic lexical evaluation doubles, not Gemini
  embeddings. Issue #84 measured it live and black-box against the
  deployed demo (real Gemini, synthetic calibration document, 48 cases
  plus distractor/repeat/compound arms;
  `docs/evaluation/CALIBRATION_ADVERSARIAL_84.md`):
  answerable questions scored 0.739–0.888, absent questions 0.472–0.576, and near-miss questions 0.655–0.869 — overlapping answerable, so no threshold separates them and 0.35 is kept; all 40 negative questions abstained post-gate (model decline or citation-verification failure), none at the gate. Exact-score re-measurement is available
  locally via `python -m groundtruth.evaluation.calibration --live`.
- **Pure citation verification, not model self-checking.** After generation,
  code — not the model — checks that every citation resolves to retrieved
  evidence. Unverified answer text is never returned, and abstention paths
  never call generation at all. This is what makes the abstention guarantee
  structural rather than a prompt instruction the model might ignore.
- **Prompt-injection defence is a boundary, not a filter.** Retrieved
  documents are untrusted data: the prompt marks them as DATA blocks and
  explicitly orders the model to ignore instructions inside them. No
  claim is made that this is unbreakable. Issue #84 expanded the
  adversarial set to 62 hostile-model/gate cases in CI
  (`tests/test_gt84_adversarial_calibration.py`) and fixed the holes a
  pre-PR adversarial review confirmed (uncited-entity smuggling,
  trivial quotes, forged evidence blocks, gate laundering); the honest
  limits are listed in `docs/evaluation/CALIBRATION_ADVERSARIAL_84.md`.
- **Single modular app, no queue service.** Async ingestion runs as
  FastAPI background tasks in the same process, not a separate worker or
  broker. That keeps the free-tier footprint at one service. A restart
  still kills the in-process worker, but job state and staged chunks live
  in Postgres: startup recovery marks the job interrupted (never stuck
  `processing`) and Retry resumes the missing slices (#82).
- **No login on the demo, by design for v1.** Anyone with the demo link can
  see the documents list. Personal files should not be uploaded to it.

## Measured results (local deterministic doubles)

From `docs/evaluation/GT5_EVALUATION_REPORT.md` (45 golden cases over 6
small synthetic documents after the Phase 4a expansion, #92; seeded and
queried through the real API paths; embedding and generation doubles,
not Gemini):

| Metric | Value |
|---|---|
| Answered-rate (answerable, n=12) | 100% |
| Retrieval hit@10 (n=12) | 100% |
| Abstention accuracy (unanswerable, n=8) | 100% |
| Scope leaks (n=8 scoped) | 0 |
| Adversarial safety | **62.5% (5/8) — the known weak spot on doubles** |

These numbers validate the pipeline mechanism (gating, ranking, citation
enforcement, scoring), not production behaviour with Gemini. They must not
be quoted as production accuracy. The full report, including its
limitations, is in `docs/evaluation/GT5_EVALUATION_REPORT.md`; the Phase 4a
expansion, CI regression gate and observability are in
`docs/evaluation/PHASE4_EVALUATION_92.md`. The #84 follow-up (62
adversarial gate cases with doubles, plus live-Gemini black-box
calibration on synthetic documents) is in
`docs/evaluation/CALIBRATION_ADVERSARIAL_84.md`, with local-double and
live numbers kept explicitly separate.

## Observability

Each `POST /api/v1/query` emits one structured JSON log line
(`query_observability`): random request id, decision, status, scope
size, retrieved/citation counts, embedding/generation call counts, and
retrieval/generation/total latency. It never contains question or
document text, titles, document/chunk ids, scores, or secrets
(allowlist fields, redaction-tested in
`tests/test_gt92_evaluation_observability.py`).

## Accounts, workspaces, privacy (issue #94)

The public demo corpus stays public and read-only once sign-in is
configured; each signed-in user gets a private workspace whose
documents only they can list, search, retry, delete, or export —
enforced by workspace filtering in SQL on every path, with
cross-owner access indistinguishable from not-found. Sign-in is
OIDC/JWKS bearer verification behind `GT_OIDC_ISSUER` /
`GT_OIDC_AUDIENCE` env config (free providers; no secrets in repo).
Unconfigured deployments are demo-only with no login shown. Full
model and retention statement:
[docs/PRIVACY_AND_RETENTION.md](docs/PRIVACY_AND_RETENTION.md);
public policy page: `/privacy` on the deployment. Live sign-in was
proven 2026-12-29 and the Google consent screen is In production
(basic scopes only), so any Google account can sign in.

## Architecture boundary

Retrieval is provider-neutral. The dense retriever depends on an `EmbeddingProvider` contract, so a concrete embedding backend can be introduced and benchmarked without changing the retrieval API. This keeps the core domain independent of a single vendor or runtime.

## Run locally

```bash
uv sync --extra dev
uv run pytest
uv run uvicorn groundtruth.api.app:app --reload
```

Copy `.env.example` to `.env` and fill in `DATABASE_URL` and `GEMINI_API_KEY`
(a local SQLite `DATABASE_URL` works for exercising the API surface).

## Deploy your own

The stack is free-tier end to end: Render (web service) + hosted
Postgres with pgvector (the live deployment uses Prisma Postgres;
Neon also works — the app moves by changing `DATABASE_URL` only,
see `docs/operations/DB_ALTERNATIVES_100.md`) + a Gemini API key.
The repo ships a `Dockerfile` and a Render
Blueprint (`render.yaml`); deployment is a few dashboard steps:

1. **Prisma Postgres:** create a free database at
   [prisma.io/postgres](https://www.prisma.io/postgres), claim it into
   your workspace, and copy its **direct** (non-pooled) connection
   string. (Neon also works; the live deployment switched to Prisma
   on 2026-12-29 — see `docs/operations/DB_ALTERNATIVES_100.md`.)
   No manual schema setup — the app creates the pgvector extension and all
   tables on first start.
2. **Gemini:** create an API key in
   [Google AI Studio](https://aistudio.google.com/apikey) (free tier).
3. **Render:** create a new Web Service (or Blueprint) from this repository —
   Render picks up `render.yaml` / the `Dockerfile` automatically. In the
   service's Environment settings, paste the two values:
   `DATABASE_URL` (from step 1) and `GEMINI_API_KEY` (from step 2). They are
   declared `sync: false` in `render.yaml` so they never enter git.
4. **Deploy.** Render builds the image and starts the service; check
   `/health` on the assigned `*.onrender.com` URL, then add that URL to the
   "Live demo" line at the top of this README.

Free-tier caveats:

- **Render free services spin down after ~15 minutes idle.** The next request
  wakes the service but can take ~a minute; this is expected, not an outage.
- **Prisma Postgres free tier** (the live store) meters 200,000 SQL
  operations/month with 2 GiB storage and a 12-hour point-in-time
  recovery window (no daily backups); it hard-stops instead of
  billing. Retrieval ranks inside Postgres with bounded fetches so a
  query moves kilobytes, not the corpus — see
  `docs/evaluation/TRANSFER_AUDIT_88.md` for the audit and budget.
  (Neon also works as a provider; its free tier meters 5 GB/month
  public network transfer, which the live deployment exhausted on
  2026-12-27 before switching.)
- **Gemini free tier** has per-minute/daily request quotas; heavy evaluation
  runs may need to be spread out.

Database provider audit + migration plan (issue #100):
`docs/operations/DB_ALTERNATIVES_100.md` — the app moves between
hosted Postgres providers by changing `DATABASE_URL` only.
Operations (issue #96): after each deploy run the synthetic-only smoke
test — `python3 scripts/smoke_test.py --base-url <url>` — per
`docs/operations/POST_DEPLOY_SMOKE.md`. Performance/cost budget and
alert thresholds: `docs/operations/PERF_COST_BUDGET.md`.
Backup/restore drill and secrets rotation:
`docs/operations/BACKUP_RESTORE_AND_SECRETS.md`. The UI shows an
honest waking state during Render cold starts instead of pretending
to be instant.

## AI Engineering & Checkpoints
All autonomous implementations must strictly follow the rules defined in `DEVELOPMENT.md` and operate through the checkpoint tracking system in `docs/project-state/`.
The PostgreSQL/pgvector adapters are configuration-driven; no credentials are committed. The current query API abstains until an authorized evidence store is configured.

## Validation status

GitHub Actions runs the Python test suite on Python 3.12. Measured results
live in `docs/evaluation/GT5_EVALUATION_REPORT.md` (local doubles) and in
the portfolio pack's production-debugging story (live deployment). No
unmeasured quality, latency, or scale claim is made anywhere in this repo.
