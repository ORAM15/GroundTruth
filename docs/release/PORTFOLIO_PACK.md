# GroundTruth — Portfolio Pack (Phase 7a, issue #98)

Draft, 2026-12-29, prepared locally while the Neon store is
suspended. Every claim below traces to a merged PR, a committed
report, or a recorded live proof; live-gated items are marked
**pending reset** and are not claimed as done. This pack supersedes
the numbers in `docs/portfolio/GT7_PORTFOLIO_PACK.md` (kept as
history; its production-debugging story GT-8…GT-11 still stands).

**Live demo:** https://groundtruth-nf8i.onrender.com — public,
synthetic documents only, no personal files. Free-tier honesty:
first visit after idle can take up to ~1 minute to wake, and the
document store is currently suspended until its monthly transfer
allowance resets (the app says so plainly instead of crashing).

## Problem

Document QA tools answer fluently and attach citations as
decoration. The failure that matters is a confident wrong answer
with a plausible source. GroundTruth inverts the order: retrieve
first, gate on evidence strength, generate only from labelled
evidence, then have **code — not the model — verify every citation**
(title, page, verbatim quote) before anything is shown. If
verification fails, the user gets an honest decline naming what was
searched. Trust is structural, not a prompt instruction.

Five user objectives (issue #61): documents fully in; answers with
receipts; honest no's in plain words; questions handled the way
people ask (specific, broad, topic-less); no silent failures.

## Architecture

One modular FastAPI app, Postgres + pgvector on Neon, Gemini free
tier, one-page vanilla-JS UI (dual theme, serif display type),
Render free tier. No LangChain, no microservices, no rewrite.

```
PDF upload → per-page extraction (pypdf, page lineage)
  → chunking → Gemini embeddings (batched ≤100, paced ≤100/min)
  → Postgres + pgvector (documents → versions → chunks → embeddings)
  → question → hybrid retrieval (dense cosine + lexical, RRF k=60)
    ranked inside Postgres with bounded fetches (#88)
  → dense gate 0.35 → grounded generation (evidence as DATA blocks)
  → pure citation verification → cited answer or honest decline
```

Large uploads (>100 chunks) stage all chunks, return 202, and a
background worker embeds resumable slices under one process-wide
quota pacer; restart leaves an honestly interrupted, retryable job
(#82). Scope selection, structured declines/partials, and broad
labelled sections compose on the same trust gates (#69–#71).
Accounts/collections with SQL-enforced isolation are built and
CI-proven with identity doubles (#94); live sign-in still needs
the browser flow plus owner OIDC setup — not yet usable. Per-query
observability logs are allowlist-only — no question/document text,
document/question ids, scores, or secrets (#92).

## Trust design (the interview core)

- **Verification is pure code.** Citations must resolve to retrieved
  evidence with exact title/page/quote; uncited names/numbers/codes
  in prose fail; forged server structure and invisible characters
  fail; unverified drafts are withheld, never shown (#68, #84).
- **Abstention is a first-class outcome**, measured, with
  structured declines (what was searched, closest below-bar
  passage, narrower suggestions) and partial answers that label
  the unsupported part (#69).
- **Documents are untrusted DATA**, never instructions; a 62-case
  adversarial/guard suite (6 hostile-model cases through the real
  API, the rest gate-level, including 5 legitimate-shape guards)
  asserts the gates withhold or abstain (#84, doubles).
- **Scope isolation is structural in SQL** — a scoped query never
  reads other documents' rows (#70, #88); workspace isolation is
  the same pattern per owner (#94).
- **Failure honesty everywhere:** explicit ingestion states (#80),
  interrupted-job retry (#82), honest 503 when the store is
  unreachable (#86), waking state on cold start (#96).

## Phase evidence table

Test counts are the suite size after each merge (CI green, reviewer
comments checked). "Live" = synthetic-document proof on the
deployed demo; the detailed live-proof log is the swarm state file
kept with the project workspace (not in this repo), and cells that
trace only to it are marked †.

| Phase | Slice | PR | Tests after | Live proof |
|---|---|---|---|---|
| 0 | Self-contained citations (#68) | #76 | 227 | Cited p.7 answer in answer text † |
| 1a | Structured declines + partials (#69) | #77 | 246 | ABSTAIN card + PARTIAL cited/labelled † |
| 1b | Scope-first UX (#70) | #78 | 263 | Two-doc header; exclusion abstains, zero leak † |
| 1c | Broad labelled sections (#71) | #79 | 297 | Cited section + not-found section + coverage note † |
| 2a | Ingestion honesty (#80) | #81 | 318 | No-text/malformed explicit states; normal cited † |
| 2b | Jobs survive restart (#82) | #83 | 338 | 600-chunk paced ingest → late-page cited answer † |
| 2c | Adversarial + live calibration (#84) | #85 | 408 | 88-query live run (see Limitations) |
| — | Honest 503 hotfix (#86) | #87 | 413 | Store-down 503 confirmed live |
| 2d | Neon transfer audit/fix (#88) | #89 | 425 | **Pending reset** (store suspended) |
| 3a | Three-zone UI + inspector (#90) | #91 | 437 | Screenshots approved by owner †; live **pending reset** |
| 4a | Golden expansion + CI gate + observability (#92) | #93 | 447 | Local/CI; live spot-check **pending reset** |
| 5a | Accounts/collections/isolation (#94) | #95 | 462 | Local/CI; live sign-in **not yet usable** |
| 6a | Production verification pack (#96) | #97 | 479 | Local/CI; smoke run **pending reset** |
| 7a | Release pack: landing/limitations/portfolio (#98) | this PR | 487 | Screenshots for owner; live **pending reset** |

Measured headlines (method + limits in `LIMITATIONS.md`): live
Gemini 24/24 answerable with key fact, 40/40 negatives abstained
(88 queries, 12 synthetic facts, 2026-12-27); doubles golden set
45 cases with adversarial 5/8 kept visible; transfer per search
cut from ≈40–60 MB to ≈5–50 KB by moving ranking into Postgres
(estimates, arithmetic in `docs/evaluation/TRANSFER_AUDIT_88.md`).

The debugging story worth telling: SQLite hid a Postgres FK
ordering bug; Gemini's 100-input batch limit; a 37 MB transaction
dying at the edge; a 100-items/minute quota forcing async
ingestion (GT-8…GT-11, `docs/portfolio/GT7_PORTFOLIO_PACK.md`); and
the 5 GB transfer burn — every search shipped the whole library
until ranking moved into SQL (#88). Each fix shipped with
regression tests.

## Screenshots index

- `docs/ui/phase3a-v2/` — three-zone UI, dark + light, desktop +
  phone, decline, inspector sheet (owner-approved look).
- `docs/ui/phase6a/` — cold-start waking state, both themes.
- `docs/ui/phase7a/` — landing receipt demo + limitations,
  desktop + phone, both themes (this slice, mock/local data).
- Stitch design concepts were owner-reviewed † before the v2 build;
  the shipped UI is vanilla CSS/JS in the owner's palettes
  (dark ink navy/indigo/teal; light ivory/coral/chartreuse).

## Demo script

Precondition: Neon reset done and smoke test green
(`docs/operations/POST_DEPLOY_SMOKE.md`); synthetic documents only.
Until then, run the script against a local instance and say so.

### 2-minute version

1. **Receipt (45 s).** Ask a specific question about a synthetic
   document; answer arrives with a citation chip (document, page).
   Click it: inspector shows the verbatim quote highlighted in the
   passage. Say: "Checked by code before it was shown."
2. **Honest no (30 s).** Ask for a fact the document does not
   contain: structured decline naming the searched scope, with
   narrower suggestions. Say: "It would rather say nothing than
   show an answer it cannot point at."
3. **Scope + broad (45 s).** Tick two documents, ask "What does
   this say about X?": labelled cited sections per document, a
   not-found section where evidence is absent, and a "what this
   does not cover" note. Header repeats the searched scope.

### 5-minute version (adds)

4. **Ingestion honesty (60 s).** Upload a blank/scanned-style PDF:
   explicit "no extractable text" state, no searchable content stored. Upload a
   large synthetic PDF: 202 + paced progress, resumable on retry.
5. **Numbers (60 s).** Live calibration 24/24 + 40/40 with sample
   limits stated; doubles adversarial 5/8 kept visible; transfer
   audit story (40–60 MB → 5–50 KB per search).
6. **Boundaries (60 s).** Public synthetic demo, free-tier
   ceilings, OCR deferred, live sign-in not yet usable, semantic
   inversion not yet checkable. End on the limitations page.

## Resume bullets (verified claims only)

- Built GroundTruth, an evidence-grounded document QA system
  (FastAPI, Postgres/pgvector, Gemini, vanilla JS) where code
  verifies every citation (title/page/verbatim quote) before an
  answer is shown, with structured abstention instead of
  unsupported answers.
- Measured live behaviour black-box on the deployed demo
  (88 synthetic queries): 24/24 answerable questions answered with
  verified citations, 40/40 negative questions abstained;
  kept the 0.35 evidence gate on that evidence and published
  method, sample sizes, and limits.
- Diagnosed a free-tier transfer exhaustion (every search shipped
  the full corpus, estimated ≈40–60 MB) and cut estimated
  per-search transfer to ≈5–50 KB by moving scope filtering and
  dense ranking into SQL/pgvector with bounded fetches (guarded
  by regression tests; live verification pending store reset).
- Shipped resumable, quota-paced async ingestion (600-chunk
  document ingested live in paced slices to a late-page cited
  answer †), scope-isolated multi-document search, broad-question
  labelled sections with coverage notes, and a dual-theme
  three-zone UI with an evidence inspector.
- Maintained a 487-test suite (at this pack) with a CI evaluation
  regression gate over a 45-case golden set and a 62-case
  adversarial/guard suite; known failures (adversarial 5/8 on
  doubles) published, not hidden.

Do not add: production accuracy, real-user counts, latency
benchmarks, or sign-in/live claims marked pending above.
