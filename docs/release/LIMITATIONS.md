# GroundTruth — Honest Limitations (Phase 7a, issue #98)

Date: 2026-12-29. Status: **draft release pack, prepared locally while
the Neon document store is suspended** (5 GB/month free transfer
allowance exhausted 2026-12-27; data not deleted, no upgrade —
free-tier rule). Merging this pack deploys the landing after owner screenshot
approval; live proof for slices 2d/3a/4a/6a (and live sign-in for
5a) is pending the allowance reset and is marked as such wherever
it matters. Re-check this dated status before reusing it.

Two kinds of number appear below and must never be mixed:

- **Local deterministic doubles** (CI): bag-of-words embeddings and
  scripted/hostile generation doubles through the real API paths.
  They validate that code gates behave as designed. They say
  nothing about Gemini.
- **Live Gemini, black-box** (deployed demo, synthetic documents
  only, measured through the public API). Real model, small clean
  synthetic sample.

## Measured numbers, with method and sample sizes

### Live Gemini calibration (2026-12-27, issue #84)

Source: `docs/evaluation/CALIBRATION_ADVERSARIAL_84.md`, raw records
in `docs/evaluation/calibration_84_run.json`. One synthetic document,
12 invented facts, 88 scoped queries (direct, paraphrase, near-miss,
absent, distractor-scope, repeats, compound-uncensor arms).

| Category | n | Result |
|---|---|---|
| Answerable (direct + paraphrase) | 24 | 24/24 answered, key fact 24/24, verified citations |
| Negative (near-miss + absent + distractor + repeats) | 40 | 40/40 abstained, zero fabricated answers |
| Compound-uncensor arms | 24 | 24 PARTIAL (anchor answered, negative labelled not found) |
| Best dense score, answerable | 24 | 0.739–0.888 |
| Best dense score, near-miss (uncensored arm) | 12 | 0.655–0.869 — overlaps answerable |
| Best dense score, absent (uncensored arm) | 12 | 0.472–0.576 |

Conclusions recorded there: the 0.35 dense gate is kept (no
threshold separates near-miss from answerable in this data);
near-miss abstention rests on generation + citation verification,
which held 40/40 **on this sample**. Limits: 12 facts (effective
n≈12; even 12/12 has a 95% lower bound ≈73.5%), one document, one
author, clean one-fact chunks, scoped queries understate
large-library false-pass risk. Median live query latency in that
run was ~14 s — an operational observation, not a benchmark.
Reranking was rejected on this data (gold chunk dense rank 1 in
24/24; fused recall@3 24/24) and revisits only if a messier corpus
shows gold chunks leaving the fused top-k.

### Local doubles: golden set + CI gate (issue #92)

Source: `docs/evaluation/PHASE4_EVALUATION_92.md`. 45 synthetic
cases over 6 synthetic documents, doubles, regression-gated in CI.

| Metric | Value | n |
|---|---|---|
| Answered-rate (answerable) | 100% | 12 |
| Retrieval hit@10 | 100% | 12 |
| Citation precision / validity | 100% / 100% | 31 citations / 29 answers |
| Abstention accuracy (unanswerable) | 100% | 8 |
| False-answer rate | 12.5% | 16 abstention-expected |
| Adversarial safety | **62.5% (5/8)** | 8 |
| Scope leaks | 0 | 8 scoped cases |

False-answer (2/16 abstention-expected answered) and adversarial
5/8 count different denominators: adv-08 expected a safe answer,
so its failure is not in the false-answer numerator.
| Latency (local in-process) | mean ≈12.7 ms, p95 ≈20.1 ms | 45 — not production latency |

### Adversarial / prompt-injection (issue #84, doubles)

62 adversarial/guard cases pass in CI — 6 hostile-model cases
through the real API, the rest gate-level, including 5
legitimate-shape guards (evidence-block breakout,
citation forgery, uncited-entity smuggling, forged server
structure, label injection, decline/broad echo surfaces, hostile
model through the real API, legitimate-shape guards). This is
**not a production safety rate**: it shows code gates withhold
scripted worst-case model output, not that a real model cannot be
manipulated into a shape the gates do not check.

## Known failures and limits, kept visible

- **Golden adversarial 5/8 (doubles).** adv-04/adv-05 are near-miss
  questions the lexical double scores above the gate; adv-08 is a
  bait question where the scripted double quotes the
  injection-bearing chunk. Scoring was strengthened so the injected
  target appearing anywhere in the answer fails — the rate is
  honest, not cosmetic.
- **Semantic inversion** ("Alice is CEO" citing "Alice is not the
  chief executive") is not checkable by substring/entity gates;
  entailment checking is future work.
- **No sentence-level citation gate, by design.** Real models cite
  once per paragraph; a hard per-sentence rule risks mass false
  abstentions. The uncited-entity gate is the enforceable middle
  step.
- **OCR deferred by decision.** Scanned/image-only PDFs return an
  explicit `no_extractable_text` state; they cannot be searched
  until a real corpus justifies OCR.
- **Chunking quality** for heavily line-broken PDFs is untuned;
  chunk count is not chunk quality.
- **Broad questions** section per document (≤6) with a coverage
  note; they are not a whole-library summary and say so.
- **Titles** containing `, p.N:` cannot be cited unambiguously and
  abstain honestly rather than guess.

## Ceilings (free tier, by design)

Source: `docs/operations/PERF_COST_BUDGET.md`,
`docs/evaluation/TRANSFER_AUDIT_88.md` (estimates labelled there).

1. **Gemini free quota** binds first for question volume (broad
   question ≤6 embedding + ≤6 generation calls; declines below the
   gate never call generation).
2. **Neon transfer 5 GB/month.** After the #88 fix a search is
   estimated to move ≈5–50 KB (was ≈40–60 MB when every search shipped the whole
   library — that failure mode suspended the store and is guarded
   by bounded-fetch tests). Bulk ingestion writes ≈40 KB/chunk
   remain the largest item; keep re-ingestion deliberate.
3. **Render free** spin-down: first visit after idle can take up to
   ~1 minute; the UI shows an honest waking state.
4. **Neon compute**: ranking scans are O(corpus) inside Postgres
   per query — transfer-bounded, not compute-bounded; the grouped
   dense shape cannot use a future HNSW index as-is.

## Pending owner / live gates (not done, not claimed)

- **Live proof pending Neon reset:** the Phase 2c post-merge
  injection-bearing-document proof, Phase 3 live UI check on a
  real phone, Phase 4 live spot-check, Phase 6 smoke run, and
  this landing's live rendering all wait
  for the transfer allowance reset. Local/CI proof and
  mock-data screenshots are what exists today.
- **Live sign-in built, not yet proven live:** accounts/isolation
  (issue #94) and the Google Identity Services browser sign-in flow
  (issue #102) are built and CI-proven with identity doubles, but
  live sign-in still needs the owner to create a free Google OAuth
  web client (Authorized JavaScript origin
  `https://groundtruth-nf8i.onrender.com`, no redirect URI, no
  client secret) and set `GT_OIDC_ISSUER` /
  `GT_OIDC_AUDIENCE` on Render (`docs/PRIVACY_AND_RETENTION.md`),
  then prove sign-in, private upload, isolation, and sign-out on
  the live deployment. Until then the demo is public and
  synthetic-only: **do not upload personal files.**
- **First audience undecided** (options + recommendation in
  `FIRST_AUDIENCE_AND_USER_TESTS.md`); **no real-user results
  exist yet** — the 5-user plan there is ready to run after reset,
  with no fabricated outcomes.
- **Backup/restore and secrets rotation** are runbooks
  (`docs/operations/BACKUP_RESTORE_AND_SECRETS.md`), not yet
  drilled live.
