# First Audience Options + 5-User Test Plan (Phase 7a, issue #98)

Status: **options analysis for the owner to decide — nothing is
picked silently, nobody has been recruited, and no user results
exist.** The test plan is ready to run after the Neon transfer
reset and a green smoke test. Do not fabricate outcomes; record
real ones in a dated addendum.

## What the product is good at today (evidence-bounded)

Controlled, text-extractable PDF collections where a wrong answer
costs more than no answer: cited claims, honest declines, scope
control, broad overviews with coverage notes. Weak fits today:
scanned corpora (no OCR), private/sensitive documents on the
public demo (sign-in live step pending), huge libraries (ranking
compute is O(corpus) per query), and latency-sensitive use
(free-tier cold starts; median ~14 s observed in the #84 live
run, an operational observation, not a benchmark).

## Options

### A. Students/researchers querying course or project documents

- Corpus: lecture notes, papers, project reports the user owns.
- Why it fits: narrow, controlled, text PDFs; citation checking
  maps to study/viva preparation; the owner can recruit peers.
- Risks: paraphrase-heavy questions stress the gate; personal
  documents require live sign-in before any real use.
- First proof: 5 peers, synthetic PDFs only, tasks below.

### B. Small-team internal docs (policies, SOPs, handbooks)

- Corpus: a team's controlled policy/handbook set.
- Why it fits: "what does the policy say about X" is exactly the
  broad-question shape; declines prevent invented policy.
- Risks: real teams need accounts, access control proof live, and
  an owner for corpus freshness — beyond demo scope today.
- First proof: one friendly team, public-safe documents only.

### C. Solo builders / portfolio reviewers (demo-first)

- Corpus: the synthetic demo library itself.
- Why it fits: zero recruitment cost; the receipt demo and
  limitations page are the product story; viva/interview ready.
- Risks: no real-user learning; feedback is about presentation,
  not task success.
- First proof: demo script in `PORTFOLIO_PACK.md`, timed.

### D. Regulated/contract review

- Explicitly **not recommended now**: semantic-inversion limits,
  no live sign-in proof, no entailment checking. Claiming this
  audience would outrun the evidence.

## Recommendation (owner decides)

**A, with C as the immediate fallback while sign-in is pending.**
A matches the corpus shape
the measurements actually cover, and recruits the owner can reach.
Run C's demo script now (locally until reset); run A's 5-user test
only after reset + smoke green, and with synthetic documents
only until live sign-in is proven — the public demo is
world-readable, so no real course or personal PDFs.
B becomes credible after the OIDC owner step and a live isolation
proof. D stays out until entailment checking exists.

Owner decision needed: pick A/B/C (or a variant) and the corpus
for the first test. Record the choice here with a date.

## 5-user task-based test plan (ready post-reset)

Preconditions: Neon reset, smoke test green
(`docs/operations/POST_DEPLOY_SMOKE.md`), synthetic documents
seeded, consent to observe + take notes, no personal files.
Session ≈20 minutes per user, think-aloud, no coaching except
after a task is abandoned. Record per task: success/fail, time,
misclicks, verbatim confusion quotes.

| # | Task (wording to user) | Success criteria |
|---|---|---|
| 1 | "Find what the document says about \<seeded fact\>." | Cited answer reached; user can state document + page |
| 2 | "Check that answer against the source." | Inspector opened from the citation; user identifies the highlighted quote as the support |
| 3 | "Ask about \<absent fact\>." | Decline understood as "not in the documents", not "broken"; user can say what was searched |
| 4 | "Search only these two documents for \<topic\>." | Scope ticked correctly; header noticed; no surprise about excluded documents |
| 5 | "Get an overview of what these say about \<topic\>." | Broad sections + coverage note understood; user names one thing not covered |
| 6 | Upload the provided PDF and ask about its last page. | Stored state understood; late-page cited answer found (or honest state explained) |

Pass bar to proceed: ≥4/5 users succeed on tasks 1–3 unaided;
every failure gets a filed issue with the observed quote before
new features. Also record: theme chosen, phone vs desktop,
cold-start reaction, and whether the limitations page was opened
and believed. Report results with n=5 stated — directional, not
statistical — and keep failures in the report.
