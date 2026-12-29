# First Audience Options + 5-User Test Plan (Phase 7a, issue #98)

Status: **first audience locked by the owner on 2026-12-29:
students/researchers (option A).** Nobody has been recruited yet
and no user results exist. The store now runs on Prisma Postgres,
smoke/injection/sign-in live proofs passed 2026-12-29, and the
Google consent screen is In production — the test plan below is
ready to run. Do not fabricate outcomes; record real ones in a
dated addendum.

## What the product is good at today (evidence-bounded)

Controlled, text-extractable PDF collections where a wrong answer
costs more than no answer: cited claims, honest declines, scope
control, broad overviews with coverage notes. Weak fits today:
scanned corpora (no OCR), private/sensitive documents on the
public demo (use a signed-in private workspace instead), huge libraries (ranking
compute is O(corpus) per query), and latency-sensitive use
(free-tier cold starts; median ~14 s observed in the #84 live
run, an operational observation, not a benchmark).

## Options

### A. Students/researchers querying course or project documents

- Corpus: lecture notes, papers, project reports the user owns.
- Why it fits: narrow, controlled, text PDFs; citation checking
  maps to study/viva preparation; the owner can recruit peers.
- Risks: paraphrase-heavy questions stress the gate; personal
  documents require sign-in (live-proven 2026-12-29).
- First proof: 5 peers, synthetic PDFs only, tasks below. **Chosen.**

### B. Small-team internal docs (policies, SOPs, handbooks)

- Corpus: a team's controlled policy/handbook set. Not chosen first.
- Why it fits: "what does the policy say about X" is exactly the
  broad-question shape; declines prevent invented policy.
- Risks: real teams need an owner for corpus freshness and
  team-level access controls beyond per-user workspaces — beyond
  demo scope today (live sign-in/isolation is proven).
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
  no entailment checking (live sign-in is now proven). Claiming this
  audience would outrun the evidence.

## Decision (owner, 2026-12-29)

**A — students/researchers — is the first audience.** It matches
the corpus shape the measurements actually cover, and recruits the
owner can reach. C (demo-first) remains the fallback presentation
mode. B is credible later now that live sign-in/isolation is
proven. D stays out until entailment checking exists.

## 5-user task-based test plan (ready to run)

Preconditions: smoke test green
(`docs/operations/POST_DEPLOY_SMOKE.md` — note its OIDC
precondition), synthetic documents seeded, each participant signs
in with their own Google account (consent screen In production)
or uses the read-only demo for read tasks, consent to observe +
take notes, no personal files — synthetic PDFs only for this
first run, even in private workspaces.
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
