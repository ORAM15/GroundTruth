# Neon Transfer Audit — Issue #88

Date: 2026-12-28. Trigger: Neon emailed 2026-12-27 that the project
used 100% of its 5 GB/month free public network transfer; the
document store is suspended until the billing-period reset. Data is
not deleted. No upgrade (free-tier hard rule). This audit is from
code inspection and arithmetic — the store is suspended, so no live
measurement was possible or attempted. Measured facts and estimates
are labelled as such.

## Root cause (measured from code)

`retrieval/service.py::_load_corpus` ran on **every** search and
loaded, unfiltered:

- every `DocumentVersionRow` and every `DocumentRow` (all columns),
- every `ChunkRow` (all columns — including both `text` and its
  duplicate `canonical_embedding_text`),
- every `ChunkEmbeddingRow` (all columns, including the vector),

then filtered scope/exclusions in Python. A query scoped to one
small document therefore shipped the **whole library** out of Neon.
Compound questions multiplied this per part; a broad question
multiplied it per section (up to 6), each section scoped to one
document yet still loading everything.

### Bytes per embedding row

- From code: embeddings are 3072-dimension
  (`gemini-embedding-001`, no reduced dimensionality requested).
  Recorded estimate: `evidence/store.py` notes 100 embedding rows
  ≈ 4 MB of SQL parameters, i.e. **≈40 KB/row** in text format (no
  binary vector loader is registered, so pgvector values travel as
  `[0.123,...]` text). Binary floor would be 3072×4 B ≈ 12.3 KB.
- Estimate (library size): known synthetic demo documents alone
  exceed 1,000 chunks (a 600-chunk and a 360-chunk document plus
  smaller ones); 1,000–1,500 chunks is the working range.

### Old cost per operation (estimates from the above)

| Operation | Old transfer | Why |
|---|---|---|
| One search (scoped or not) | **≈40–60 MB** | 1,000–1,500 embedding rows × ≈40 KB, plus all chunk text ×2 |
| Compound question (2–3 parts) | ≈80–180 MB | one full corpus load per part |
| Broad question (≤6 sections) | ≈240–360 MB | one full corpus load per section |
| Calibration run, 88 scoped queries (#84) | **≈3.5–5.3 GB** | 88 × full-library load, despite single-document scope |
| Document list | a few KB | per-document aggregates; full job/document rows |
| Ingestion (per 100-chunk slice) | ≈4 MB written | embedding rows app→Neon; slice reads were already bounded |
| `/ready`, hourly checks | negligible | `SELECT 1`, document list |

The 88-query calibration alone plausibly accounts for most of the
5 GB; ordinary live-proof queries, broad/compound questions and
ingestion writes account for the rest. Nothing here required
abuse — the query path was simply O(library) in transfer.

## Fix (this PR)

- Scope/exclusion filtering in SQL `WHERE`, never after the fetch.
  A scoped query does not read other documents' rows at all.
- Dense ranking inside Postgres/pgvector: cosine distance,
  per-document `ROW_NUMBER` cap, `LIMIT`; only
  `(chunk_id, document_id, ordinal, score)` rows return. Zero
  vectors map to score 0.0 (pgvector NaN distance is guarded, so
  it can never slip past the abstention gate); duplicate embedding
  rows collapse to their minimum score (conservative).
- Lexical ranking as a SQL occurrence-count expression with the
  same caps (`str.count` semantics, exact for ASCII and tested
  against the Python retriever; non-ASCII case folding follows
  the database `lower()` and can differ — lexical ranking only);
  chunk text fetched only for final hits after fusion (≤top_k
  texts regardless of library/document count), plus the one
  closest passage on a decline.
- Metadata/count/list queries select needed columns only;
  `canonical_embedding_text` is never selected on query/list paths.
- SQLite (tests/dev, never Neon) has no vector operator: it scores
  the SQL-filtered corpus embeddings in Python. Same semantics,
  exercised by the full suite; the Postgres path is compile-tested
  and must be live-verified after the Neon reset.

Semantics preserved: same dense gate (0.35 calibration from #84
remains valid — same cosines, pgvector float32 vs Python float64
rounding ≈1e-7), same lexical counts, same per-document caps,
same RRF fusion, scope isolation now structural in SQL. Deliberate
differences: deterministic `chunk_id` tie-breaks (ranking and
searched-titles order; previously database-unspecified),
duplicate-embedding minimum, lexical expression capped at 128
distinct question terms, `top_k < 1` now raises on every path
(API already bounds it to 1–100), non-finite query vectors and
threshold values fail/fall back loudly instead of slipping past
the gate.

## New cost and transfer budget (estimates)

| Operation | New transfer |
|---|---|
| One search, typical demo scale | **≈5–50 KB** (metadata + capped ranking rows + ≤20 candidate texts) |
| Unscoped, any document count | metadata O(documents) small rows + ≤top_k hit texts (≤1.8 KB each) |
| Broad question, 6 sections | ≈30–300 KB |
| 88-query calibration rerun | ≈0.4–4 MB total |

Budget: 5 GB/month ÷ 50 KB/query ≈ **100,000 queries/month**
(≈3,300/day sustained) before transfer binds — Gemini free-tier
quota is reached long before that. Direction assumption: the
query vector itself is ≈40 KB app→Neon per search (sent again
only if a final hit needs a dense-score lookup); if Neon's
metering counts ingress as well as egress, per-query cost
roughly doubles and the budget halves to ≈50,000/month — still
ample. Compute is not free either: dense/lexical ranking scans
are O(corpus) *inside* Neon per query (transfer-bounded, not
compute-bounded), and the grouped dense shape cannot use an
HNSW index if one is added later. Ingestion writes remain
≈40 KB/chunk app→Neon (≈24 MB for a 600-chunk document), so
bulk re-ingestion is now the largest remaining transfer item and
should stay deliberate. Document-list polling and `/ready` remain
negligible.

## Acceptance boundary

Local/CI proof only in this PR (bounded-fetch SQL-spy tests,
lexical exactness, gate/scope suite unchanged at 413 tests + 12
new). Live proof — documents/query working on the deployed demo
with sane transfer — can only run after the Neon allowance
resets, and is the orchestrator's first step then, before Phase 3.
