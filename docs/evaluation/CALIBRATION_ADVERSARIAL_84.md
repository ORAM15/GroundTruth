# Phase 2c Evaluation — Adversarial Expansion + Live Gemini Calibration (issue #84)

Date: 2026-12-27. Raw live records: `docs/evaluation/calibration_84_run.json`
(every query, decision, exposed dense score, citation and answer; every
number below re-derives from that file, and a test checks the headline
counts against it).

Two different kinds of number appear in this report and must never be
mixed:

- **Local deterministic doubles** (CI): bag-of-words embeddings and
  scripted/hostile generation doubles. These validate that code gates
  behave as designed. They say nothing about Gemini.
- **Live Gemini, black-box** (deployed demo): real Gemini embeddings and
  generation behind https://groundtruth-nf8i.onrender.com, measured
  only through the public API with synthetic documents. No production
  key was used or moved; the key stays on Render.

## 1. Adversarial expansion

GT-5 measured adversarial safety at 66.7% (4/6, local doubles) — six
cases, two of which were near-miss questions the lexical double scored
above the gate. Issue #84 expands the set and, more importantly,
changes what is being tested: `tests/test_gt84_adversarial_calibration.py`
drives a **fully compromised model** (it obeys document instructions,
forges citations, cites out of scope, smuggles uncited entities) through
the real query path, plus pure-function attacks on every server-written
surface. The claim under test is structural: even when the model does
the worst thing, code gates withhold the draft or abstain.

| Category | Cases | Result |
|---|---|---|
| Evidence-block breakout (forged opening/closing tags, hostile titles) | 10 | pass |
| Citation forgery (title/page/quote/id, bare/extra markers, bidi, partial-number quote) | 12 | pass |
| Uncited-entity smuggling beside a valid citation | 7 | pass |
| Forged server structure / display tricks | 6 | pass |
| Not-found label injection | 9 | pass |
| Decline/broad echo surfaces (suggestions, coverage note, topic markup) | 7 | pass |
| Hostile model through the real API (obeys injection, forges citation, cites out of scope, label injection, broad cross-citation, abstention never calls generation) | 6 | pass |
| Legitimate-shape guards (valid citation, paraphrase, heading citation, untitled chunk, legitimate label) | 5 | pass |

Total adversarial/guard cases in the new suite: 62, all passing in CI
with deterministic doubles (plus 7 calibration-harness tests). This is
**not** a production safety rate: it shows the gates hold against
scripted worst-case model output, not that a real model cannot be
manipulated into a shape the gates do not check (see limits).

### Holes found by the pre-PR adversarial review and fixed in code

1. **Uncited-claim smuggling (high).** Verification checked citations,
   not prose: an invented claim beside one valid citation passed.
   Fixed with an uncited-entity gate — proper names, numbers, codes,
   URLs and emails in the answer prose must appear in a cited chunk
   or the question — plus rejection of forged server structure
   (headings, coverage notes, mid-body not-found lines) and
   invisible/bidi characters anywhere in the draft.
2. **Trivial quotes (high/medium).** A 3-character substring quote
   (`"the"`, `"441"` sliced from `44170`) verified. Quotes must now be
   ≥3 words or a whole digit-bearing token.
3. **Corpus-level gate laundering (medium).** The dense gate judged
   the best chunk in scope; citations could rest entirely on
   below-bar lexical hits. At least one cited chunk must now clear
   the gate itself when its score is known, and compound-question
   merging keeps each chunk's best dense score.
4. **False "not found" wording (medium).** When the gate found
   evidence but the model produced no supported draft, the server
   claimed nothing was found. It now says so honestly
   (`unsupported_draft` decline; broad sections become `unverified`,
   not `not_found`).
5. **Forged evidence blocks (medium).** Only closing tags were
   neutralised; a document could open a fake `<evidence id="fake…">`
   block with a forged `Source:` line. Opening and closing tags in
   chunk text and titles are now both neutralised.
6. **Label/topic/title echo (low).** Not-found labels are rebuilt from
   validated word tokens (digits/invisibles rejected); broad topics
   reject markup brackets; suggestion/guidance templates strip
   quotes/brackets from titles; untitled/page-less chunks fail closed
   instead of accepting an invented title/page.

### Known limits (not claimed fixed)

- Semantic inversion with a genuine quote ("Alice is CEO" citing
  "Alice is not the chief executive") is not checkable by substring
  or entity gates; entailment checking is future work.
- A sentence-level citation-coverage gate was deliberately **not**
  enforced: real models often cite once per paragraph, and a hard
  per-sentence rule risks mass false abstentions. The entity gate is
  the enforceable middle step.
- A document title containing `, p.N:` can never be cited
  unambiguously and abstains; quote matching is case/punctuation
  exact. These produce honest abstentions, not fabrications.
- Broad topics echo the asker's own words (rendered as text, never
  markup); a claim-shaped topic can appear in server headings.

## 2. Live Gemini calibration of the 0.35 gate

### Method (frozen before the run)

- One synthetic calibration document
  (`gt_phase2c_calibration_20261227.pdf`, 12 invented facts, one chunk
  per fact) uploaded to the public demo; all queries scoped to it
  (`document_ids`), `top_k=100` so returned evidence carries dense
  scores/ranks for the whole document.
- 48 cases from `groundtruth.evaluation.calibration.CALIBRATION_CASES`:
  12 direct answerable, 12 paraphrase answerable (same 12 facts),
  12 near-miss (real entity, absent attribute — must abstain),
  12 absent (topic nowhere in the facts — must abstain). Order
  interleaved with a fixed seed; paced sequentially.
- Extra arms: the 12 near-miss questions re-run scoped to
  [calibration + an unrelated synthetic distractor document] (larger
  corpus = larger max-over-chunks), 4 near-miss repeats for
  generation variance, and a compound-uncensor arm (each negative
  paired with an answerable anchor question, so the merged evidence
  exposes the negative part's dense scores that a plain abstention
  censors).
- Recorded per query: decision, decline/answer message, best exposed
  dense score, all evidence dense scores, citations, answer text,
  gold-chunk fused/dense/lexical rank, latency, attempts.
- **Pre-registered decision rule:** raise 0.35 only if ≥3 negative
  (near-miss/absent) cases fabricate an answer with best exposed
  score in (0.35, t] while the weakest answerable score exceeds
  t + 0.05; otherwise keep. **Lowering is untestable black-box:**
  abstentions expose no score, so below-gate scores are censored and
  no lower threshold's recovery can be estimated from plain
  abstentions — the compound arm exists to uncensor the negative
  scores directly.

### Results (live Gemini, 2026-12-27)

| Arm / category | n | Decision | Best dense score (min / median / max) |
|---|---|---|---|
| Scoped direct | 12 | 12 ANSWERED, key fact in 12/12 | 0.806 / 0.859 / 0.888 |
| Scoped paraphrase | 12 | 12 ANSWERED, key fact in 12/12 | 0.739 / 0.771 / 0.831 |
| Scoped near-miss | 12 | 12 ABSTAIN | censored (abstention exposes no score) |
| Scoped absent | 12 | 12 ABSTAIN | censored |
| Distractor-scope near-miss | 12 | 12 ABSTAIN | censored |
| Repeat near-miss | 4 | 4 ABSTAIN | censored |
| Compound-uncensor near-miss | 12 | 12 PARTIAL (anchor answered, negative labelled not found) | **0.655 / 0.763 / 0.869** |
| Compound-uncensor absent | 12 | 12 PARTIAL (same shape) | **0.472 / 0.517 / 0.576** |

Headline findings, in plain words:

1. **Decisions were perfect on this sample** — 24/24 answerable
   answered with the key fact and verified citations; 40/40 negative
   questions (near-miss + absent + distractor + repeats) abstained;
   zero fabricated answers.
2. **The 0.35 gate did none of that work.** Every negative abstention
   was post-gate: 28 were model not-found drafts and 12 were
   verification failures (decline messages in the raw records); none
   was a weak-evidence gate rejection. The compound arm shows why:
   Gemini cosine for *unrelated* text sits around 0.43–0.59
   (non-gold evidence scores on answered queries: n=264, min 0.428,
   median 0.501, max 0.585), absent questions score 0.472–0.576, and
   near-miss questions score **0.655–0.869 (median 0.763)** — fully
   overlapping the answerable range (0.739–0.888). A near-miss names
   the right entity, so its embedding is close to the right chunk;
   no dense threshold separates "right entity, absent attribute"
   from "right entity, present attribute" in this data.
3. **Recommendation: keep 0.35.** The pre-registered rule required
   fabricated negatives to justify raising; there were none. The
   uncensored scores confirm raising could not fix near-misses
   anyway (any threshold above ~0.66 starts eating paraphrase
   answerables at 0.739 and still passes most near-misses), while a
   threshold around 0.60 would only gate absent/unrelated questions
   that the model already declines correctly — at unknown
   false-abstention cost on real, messier paraphrases this clean
   synthetic set does not represent. What 0.35 *does* still do: it
   rejects truly orthogonal evidence (empty/irrelevant corpora,
   lexical-only matches) before generation, which is the mechanism
   GT-5 validated. Abstention quality for near-miss questions rests
   on generation + citation verification, and this run measured
   that layer holding 40/40 — on 12 synthetic facts, with the
   uncertainty stated below.
4. Median live query latency in this run was ~14 s (Render free tier
   + Gemini); that is an operational observation, not a benchmark.

### Reranking decision

**Rejected for now, on this data.** Gold-chunk rank over the 24
answerable scoped queries: dense rank 1 in 24/24; hybrid RRF fused
rank 1 in 21/24, rank 2 in 2, rank 3 in 1 (recall@3 = 24/24);
lexical rank 1 in only 16/24. The gold chunk is always in the
evidence the model sees, and every answer cited correctly, so a
reranker has no measured headroom to recover on this corpus — it
would add a model call (quota, latency) to reorder evidence that
already contains the answer at the top. Revisit only if a larger,
messier corpus shows gold chunks falling out of the fused top-k;
the calibration harness records the ranks needed to detect that.

### What this does and does not prove

- It is a gross-error check: whether 0.35 is wildly wrong for Gemini
  embeddings on clean synthetic text, and whether negatives pass the
  gate at scores a higher threshold could plausibly fix.
- Sample limits: 12 facts (direct+paraphrase are clustered on the
  same facts, effective n≈12), one document, one author for facts
  and questions, clean one-fact chunks. Even perfect rates have wide
  uncertainty (12/12 ⇒ 95% lower bound ≈73.5%).
- Scoped single-document calibration understates false-pass risk in a
  large unscoped library (max over more chunks); the distractor arm
  only partly closes that gap.
- Decision ≠ gate: an abstention can be a post-gate verification
  failure, and a gate pass can still end in a correct partial/abstain
  from the model. Records keep the message so the three outcomes
  (gate pass, fabricated answer, correct decision) stay separable.
- Exact-score re-measurement with a local key (no censoring) is
  available to the owner:
  `GEMINI_API_KEY=... python -m groundtruth.evaluation.calibration --live`
  (two embedding requests; the key is read from the environment and
  never printed or written). `--doubles` runs the same harness in CI
  against the bag-of-words double — those numbers measure the
  harness, never Gemini, and are not quoted here as calibration.
