# GroundTruth — Honest Limitations (Phase 7a, issue #98)

Date: 2026-12-29. Status: **release pack live.** The Neon document
store's 5 GB/month free transfer allowance was exhausted 2026-12-27
(data not deleted, no upgrade — free-tier rule); the store switched
to free Prisma Postgres on 2026-12-29 (issue #100 audit, direct
connection, Singapore, no payment method; Neon left untouched as
rollback). The same day, live proof passed on the new store: the
synthetic smoke script (all 7 checks), the Phase 2 injection proof,
the desktop three-zone UI check in both themes, and Google sign-in
with private-workspace isolation (private synthetic upload, cited
answer; anonymous API shows only public documents). That session
also found a sign-out defect — private content stayed on screen
until reload — fixed in issue #104, live re-proven without a
reload, and the Google consent screen published In production.
Remaining gates are listed at the end and
marked as such wherever they matter. Re-check this dated status
before reusing it.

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

## PDF loves me tools (issue #108, slice 8a)

- Tools run in the browser only (files never upload); guards are
  50 MB per file, 100 MB total, 2,000 pages, so very large documents
  that server-side tools accept will be refused here in plain words.
- Password-protected PDFs cannot be opened by these in-browser
  tools; unlock a copy with the slice-8c Unlock tool first. Corrupt
  files get a plain-words error, never a silent failure.
- Crop trims the visible page box; content outside the crop box may
  still exist in the file — crop is not redaction.
- Watermark/page-number text uses a built-in font (plain letters,
  numbers, punctuation); other scripts are refused honestly for now.
- Copy-pages tools (merge/split/remove/organize) do not carry over
  bookmarks/outlines, form fields, or document metadata.
- PDF-to-JPG converts at most 200 pages per run and caps canvas
  size; JPEG 2000/JBIG2 images may not render (optional WASM
  decoders not vendored). Organize shows the first 200 pages for
  reordering; all pages are still saved in order.

## PDF loves me edit & sign tools (issue #110, slice 8b)

- Edit adds flattened items on top of pages (text/image/shape/
  highlight/freehand); it does not rewrite existing text, and
  stamped text uses a built-in font (plain letters/numbers/
  punctuation).
- Sign stamps a signature picture (drawn/typed/uploaded) — a
  visual e-signature, not a cryptographic digital signature: it
  does not prove who signed or detect later changes. There is no
  signature-request sending.
- Redact flattens every marked page to an image with solid black
  boxes, so covered text is removed rather than hidden; flattened
  pages lose selectable/searchable text and links. Unmarked pages
  keep their text. Users must still check the output — a box that
  misses part of a secret does not redact it.
- Forms fills AcroForm fields pdf-lib can read (text/checkbox/
  radio/dropdown/option list, first 200 shown); signature/button
  fields are left unchanged and said so. XFA forms have no
  AcroForm fields to list, so they report no fillable fields.
- Compare and extract use the text layer only: scanned/image PDFs
  have nothing to compare or extract (use OCR PDF, slice 8d),
  layout and picture changes are not detected, and Markdown
  headings are a basic font-size guess with no table/column
  reconstruction.
- Metadata edits write the Info dictionary and remove any XMP
  metadata stream so old title/author values do not linger.
- Scan needs a browser camera permission; without it, image
  upload is the fallback. No automatic edge detection or
  perspective correction yet.

## PDF loves me secure & optimize tools (issue #112, slice 8c)

- These six tools upload to GroundTruth (labelled in the UI) and
  are processed in memory, not stored: 25 MB / 1,000-page caps,
  per-caller rate limit. The slice-8d Office/HTML tools below
  upload the same way; every other PDF loves me tool keeps the
  no-upload property.
- Protect uses AES-256 (revision 6) with a random discarded owner
  password; print/copy permission flags are honoured by most
  readers but are not a lock against someone who has the password.
  Unlock only tries the password typed — no guessing or cracking.
- Compress levels trade image quality for size (balanced ≤1600px,
  strong ≤1024px, metadata removed; strong also removes embedded
  files). Some PDFs are already optimal and will not shrink; the
  tool says so and offers the original. No target size is promised.
- Repair recovers pages a tolerant parser can still read; truly
  destroyed content stays destroyed, and annotations/form fields/
  embedded files may not survive. The report states pages kept.
- PDF/A-style is not certified PDF/A: encryption/active content
  removal and metadata tidying only; font embedding and colour
  profiles are not validated. Do not submit it where certified
  PDF/A is required.
- Web to PDF renders a basic text layout of a public page (no
  design, images, JavaScript, or login pages), blocks
  private-network addresses, and caps page size/time. Some sites
  block automated fetches and will fail honestly.

## PDF loves me Office & OCR tools (issue #114, slice 8d)

- Office conversions are basic fidelity, labelled in the UI and in
  every result note: text and structure (headings, paragraphs,
  lists, tables, slide text, images) are kept; exact layout, fonts,
  colours, columns, charts, animations, headers/footers, speaker
  notes, and design are not. There is no LibreOffice on the free
  tier, so this is not a pixel-faithful converter.
- Word/Excel/PowerPoint to PDF, Office to PDF, PDF to
  Word/Excel/PowerPoint, and HTML to PDF upload to GroundTruth
  (labelled) and process in memory, not stored: 25 MB cap,
  zip/XML/macro preflight (macro-enabled and legacy .doc/.xls/.ppt
  files refused), row/column/sheet/slide/page caps with honest
  truncation notes. Excel formulas show last calculated values and
  are not recalculated. PDF-to-Office needs a text layer; scanned
  PDFs are pointed at the OCR tools.
- OCR PDF runs entirely in the browser (vendored Tesseract.js,
  English + Hindi): the scanned file never uploads, but the first
  run downloads the engine/language data (~7 MB English, more for
  Hindi) from this site. At most 30 pages per run. OCR is
  best-effort — names, numbers, and handwriting can be misread;
  the searchable PDF keeps original pages with an invisible text
  layer, and low-confidence words may be skipped there while still
  appearing in the text download. The 'wasm-unsafe-eval' CSP
  allowance exists only on the PDF loves me page and the vendored
  Tesseract assets, for WASM compilation; plain 'unsafe-eval'
  remains banned site-wide.
- PDF to Word/Excel (OCR) run OCR in the browser, then upload only
  the extracted text (in memory, not stored) to build the file;
  the scanned PDF itself never uploads. Their cards say so.
- HTML to PDF never runs scripts and never fetches anything:
  styles, images, and linked resources are ignored; the result is
  a clean text layout.

## PDF loves me AI & workflow tools (issue #116, slice 8e)

- AI Summarizer and Translate PDF keep the PDF file in the browser
  and send only the extracted (or pasted) text to GroundTruth and
  Google Gemini, in memory, not stored or logged. The UI warns
  against personal/sensitive documents. Caps: 60 pages / 60,000
  characters per run, truncation stated; tighter per-caller rate
  limit because free Gemini quota is shared and binding. Quota or
  service failures are plain-words errors, never fabricated output.
- Summaries are structured (overview, key points, sections) with a
  page reference on every point, validated in code against the
  supplied pages before display; a summary without verifiable refs
  is withheld. Document text is treated as untrusted data in the
  prompt (injection discipline), but AI can still misread or omit —
  summaries are not citations and must be checked against the
  original. Scanned PDFs need OCR first.
- Translation is machine translation into 12 languages,
  page-by-page, with numbers/names asked to stay exact and a
  warning when source numbers are missing from the output. A
  translated PDF is offered for Latin/Devanagari scripts; other
  scripts get .txt/.md only, stated in the result.
- Workflow chains 2–4 steps (merge/rotate/page numbers/watermark
  in the browser; compress/repair/PDF/A-style/unlock/protect on the
  server in memory) with per-step status and honest stop-on-error.
  "Use in another tool" carries any PDF result into a chosen next
  tool without re-upload. Protect should be the last step: later
  browser steps cannot open a protected PDF.
- Final parity audit: `docs/PDF_LOVES_ME_PARITY.md`. Honest gaps:
  no certified PDF/A, no exact Office layout, no cryptographic
  digital signature, no signature requests to other people, no
  password cracking, OCR only English/Hindi.

## Ceilings (free tier, by design)

Source: `docs/operations/PERF_COST_BUDGET.md`,
`docs/evaluation/TRANSFER_AUDIT_88.md` (estimates labelled there).

1. **Gemini free quota** binds first for question volume (broad
   question ≤6 embedding + ≤6 generation calls; declines below the
   gate never call generation).
2. **Database operations (Prisma Postgres free tier).** The live
   store switched from Neon to Prisma Postgres on 2026-12-29 after
   Neon's 5 GB/month transfer allowance was exhausted; Prisma meters
   SQL operations instead of transfer (200,000/month free allowance;
   the switch-day smoke + injection proof used 55). After the #88
   fix a search is estimated to move ≈5–50 KB (was ≈40–60 MB when
   every search shipped the whole library — that failure mode
   suspended the Neon store and is guarded by bounded-fetch tests).
   Bulk ingestion remains the largest item; keep re-ingestion
   deliberate.
3. **Render free** spin-down: first visit after idle can take up to
   ~1 minute; the UI shows an honest waking state.
4. **Database compute**: ranking scans are O(corpus) inside Postgres
   per query — transfer-bounded, not compute-bounded; the grouped
   dense shape cannot use a future HNSW index as-is.

## Pending owner / live gates (not done, not claimed)

- **Live-proven 2026-12-29 on Prisma Postgres:** synthetic smoke
  run (Phase 6), injection-bearing-document proof (Phase 2),
  desktop three-zone UI in both themes (Phase 3), Google
  sign-in + private-workspace isolation (Phase 5; immediate
  sign-out clearing fixed in #104 and live re-proven without a
  reload), and the Prisma point-in-time-restore backup drill
  (Phase 6; restored to a new drill database, production
  untouched, drill copy deleted). Full evidence table:
  `FINAL_VERIFICATION.md`. Still pending: the Phase 3 UI verdict
  on the owner's real phone and the 5-user test.
- **Google consent screen In production:** published 2026-12-29
  (External, basic scopes only, homepage +
  `https://groundtruth-nf8i.onrender.com/privacy` URLs registered), so any Google account can sign in to a private
  workspace. Anonymous visitors get the read-only synthetic
  demo: **do not upload personal files to it.**
- **First audience chosen: students/researchers** (options +
  recommendation in `FIRST_AUDIENCE_AND_USER_TESTS.md`);
  **no real-user results exist yet** — the 5-user plan there is
  ready to run with synthetic documents, with no fabricated
  outcomes.
- **Backup/restore drilled live 2026-12-29** via Prisma
  point-in-time recovery (free tier: 12-hour window, no daily
  backups — a real ceiling, see `FINAL_VERIFICATION.md`).
  Secrets rotation remains a runbook
  (`docs/operations/BACKUP_RESTORE_AND_SECRETS.md`), not yet
  exercised.
