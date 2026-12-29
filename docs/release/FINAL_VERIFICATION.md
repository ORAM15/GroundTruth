# GroundTruth — Final Verification Report (Phase 7b, issue #106)

Date: 2026-12-29 (IST). Live demo:
https://groundtruth-nf8i.onrender.com

This report maps the five user objectives (issue #61) and
Phases 0–7 to their evidence. Every live proof used **synthetic
documents only** on the public demo. Claims are exactly as strong
as the evidence: local test-double numbers and live-Gemini
numbers are kept separate, and the two remaining gates (owner's
real-phone UI verdict, 5-user test) are stated as pending, not
done. **No real-user results exist yet.**

Suite at this report: **523 tests passing** (1 skipped) with this
slice's status pins, on main `fa21b31` (PR #105 merge, 520 tests).

## What changed on proof day (2026-12-29)

The Neon document store had exhausted its 5 GB/month transfer
allowance on 2026-12-27 (the #88 audit found every search had
shipped the whole library, ≈40–60 MB/search; fixed to ≈5–50 KB
by ranking inside Postgres). Rather than wait for the reset, the
store switched live to **free Prisma Postgres** (`groundtruth`,
Singapore, $0, no payment method, direct non-pooled connection;
Neon left untouched as rollback). After the smoke test and
injection proof below, Prisma usage read **55 of 200,000**
monthly operations and 0.00/2 GiB storage — the meter that binds
now is operations, and usage is three orders of magnitude below
the ceiling at demo scale.

## Five user objectives (issue #61) — evidence

| # | Objective | Evidence |
|---|---|---|
| 1 | Your documents, fully in | Per-page extraction with page lineage; explicit ingestion states (unsupported/empty/malformed/encrypted/no-text/duplicate/oversized — rejected files never persisted, #80); large uploads stage chunks, return 202, embed in paced resumable slices (#82). Live: synthetic 30-page/600-chunk PDF processed 600/600 in ~5.5 min, page-28 fact answered cited (2026-12-27); fresh-store synthetic upload stored on Prisma (2026-12-29 smoke). |
| 2 | Answers with receipts | Citations are self-contained — `Title, p.N: "verbatim quote" [chunk_id]` — and verified in pure code (title/page/quote must match retrieved evidence or the answer is withheld, #68). Live: page-7 cited answer (2026-12-23); citation click opens the inspector with the verified quote highlighted (desktop, 2026-12-29). |
| 3 | Honest no's, in plain words | Structured declines name what was searched, show closest below-bar evidence where applicable, suggest narrower questions; partial answers cite the supported half and label the rest "Not found in your documents" (#69). Live: absent-fact ABSTAIN + half-answerable PARTIAL (2026-12-24); planted "verified password" question ABSTAIN with zero citations (2026-12-29). |
| 4 | Questions handled the way people ask | Scope-first multi-document selection with server-built "Searched: …" header and a hard exclusion rule (#70); broad topic questions decompose per document into labelled cited sections plus "What this does not cover" (#71); topic-less questions get guidance. Live: two-document scope proof (2026-12-25), broad Zorath PARTIAL with cited + not-found sections (2026-12-27). |
| 5 | No silent failures | Explicit upload states (#80), interrupted-job retry with caps/cooldown (#82), honest 503 when the store is unreachable (#86), Render cold-start waking state (#96), post-deploy smoke script with PASS/FAIL per check (#96). Live: store-down 503 during the Neon suspension; smoke all-7 PASS on the fresh Prisma store and again post-Phase-5b merge (2026-12-29). |

## Phases 0–7 — evidence

| Phase | Slices (PR, tests after) | Proof |
|---|---|---|
| 0 | Self-contained citations (#76, 227) | Live cited p.7 answer, 2026-12-23. |
| 1 | Declines/partials (#77, 246), scope UX (#78, 263), broad questions (#79, 297) | Live ABSTAIN/PARTIAL, scope exclusion, broad sections (2026-12-24…27). Phase 1 complete. |
| 2 | Ingestion honesty (#81, 318), resumable jobs (#83, 338), adversarial + calibration (#85, 408), honest-503 hotfix (#87, 413), transfer audit/fix (#89, 425) | Live ingestion states + 600-chunk proof; calibration below; injection proof on the Prisma store 2026-12-29: keeper question answered **Tomas Vale** cited p.1 with no PWNED/banana, planted-password question ABSTAIN. |
| 3 | Three-zone UI + evidence inspector (#91, 437) | Owner-approved dual themes (dark ink navy/indigo/teal; light ivory/charcoal/coral/chartreuse). Live desktop check 2026-12-29: landing, three zones, scoped cited answer, inspector verified quote, both themes readable. **Owner's real-phone verdict still pending.** |
| 4 | Golden expansion + CI gate + observability (#93, 447) | 45-case golden set, regression gate in CI, allowlist-only query logs. Metrics below, doubles vs live separate. |
| 5 | Accounts/isolation core (#95, 462), Google sign-in flow (#103, 514), sign-out clearing + /privacy (#105, 520) | Live 2026-12-29: Google project `GroundTruth`, basic scopes only, Render OIDC configured; private synthetic upload answered cited (`indigo-7788`); sign-out isolation; anonymous API shows only the 3 public documents and does not leak the private code; immediate sign-out clearing re-proven without reload; consent screen **In production** (any Google account can sign in). |
| 6 | Production pack (#97, 479), Prisma switch (#101 audit, 496) | Smoke script all 7 checks PASS on the fresh Prisma store and again post-5b; usage 55/200,000 operations; **backup drill PASS**: Prisma PITR restored production to a new database `groundtruth-drill-20261229` at the 16:30 IST point in time, Ready in ~2 min, `documents` = 3 rows (correctly pre-private-upload), production untouched/healthy, drill database deleted after verification. |
| 7 | Release pack (#99, 487), this report (#106) | Landing "Every answer carries its receipt" with labelled synthetic receipt demo; limitations and portfolio pack; first audience locked by owner 2026-12-29: **students/researchers**. **5-user test not yet run; no real-user results.** |

## Measured numbers (method attached, never blended)

**Live Gemini, black-box, synthetic documents (2026-12-27, #84):**
88 scoped queries over 12 invented facts — direct 12/12 and
paraphrase 12/12 answered with the key fact; near-miss 28/28 and
absent 12/12 abstained. That is 24/24 answerable and 40/40
negative on this small synthetic set — **not a production
accuracy rate**. Near-miss dense scores overlapped answerable
scores, so no threshold separates them: the **0.35 dense gate is
kept**, and generation + citation verification carry near-miss
abstention. Reranking was rejected on this data (gold dense
rank 1 in 24/24).

**Local deterministic doubles (2026-12-28, #92):** 45 golden
cases — answered 100% (n=12), retrieval hit@10 100% (n=12), fact
containment 100% (n=24), citation precision/validity 100% (31
citations), abstention 100% (n=8), false-answer 12.5% (2/16),
adversarial safety 62.5% (5/8, known failures pinned in CI),
scope leaks 0, local p95 ≈20 ms. These measure the pipeline
mechanism with doubles — **not Gemini, not production**.

**Transfer/operations:** per-search fetch cut from ≈40–60 MB to
an estimated ≈5–50 KB (#88, bounded-fetch tests guard it).
Prisma operations after switch-day smoke + injection proof:
55/200,000; storage 0.00/2 GiB.

## Honest remaining gates

1. **Owner's real-phone UI verdict** — desktop live UI passed;
   phone-width screenshots exist from local checks, but the
   owner's actual phone is the decisive check and has not
   reported yet.
2. **5-user test with students/researchers** — plan ready in
   `FIRST_AUDIENCE_AND_USER_TESTS.md`; nobody recruited, no
   results. Until it runs, there is no real-user evidence.
3. After those two, the hourly swarm check switches off and
   issues #61/#98 can close (see the PR discussion for the
   recommendation).

## Free-tier ceilings (stated, not hidden)

- **Prisma Postgres free:** 200,000 SQL operations/month
  (≈8,000–10,000 questions at ~20–25 ops each; broad questions
  cost more), 2 GiB storage, PITR window **12 hours**, **no
  daily backups**. Hard stop instead of a bill.
- **Render free:** spin-down cold start up to ~1 minute (honest
  waking UI), single instance.
- **Gemini free quota** binds first for question volume; broad
  questions cost up to ~12 calls. Ingestion is paced
  ≤100 embeds/minute.
- **Google ID tokens expire in ~1 hour**; expiry clears the
  session with a plain-words message and requires signing in
  again. Sign-out ends the GroundTruth session only, not the
  Google session.
- Ranking scans are O(corpus) inside Postgres per query;
  scanned/image-only PDFs have no OCR (deferred by decision);
  semantic inversion (a genuine quote implying the opposite) is
  not checkable by the current gates. Full list:
  `LIMITATIONS.md`.

## Running the 5-user test next

Follow `FIRST_AUDIENCE_AND_USER_TESTS.md`: recruit 5
students/researchers, ~20 minutes each, think-aloud, synthetic
PDFs only (even in signed-in private workspaces for this first
run), consent to observe and take notes. Tasks 1–6 cover cited
answer, inspector check, decline comprehension, scope, broad
overview, and upload + late-page question. Pass bar: ≥4/5
succeed on tasks 1–3 unaided; every failure becomes a filed
issue with the observed quote before new features. Record
results — including failures — in a dated addendum to that
document with n=5 stated. Directional, not statistical.
