# Post-Deploy Smoke Test — Runbook (issue #96)

One command proves a deploy actually works end to end, using synthetic
data only. It never touches personal documents and sends no credentials.

```bash
python3 scripts/smoke_test.py --base-url https://groundtruth-nf8i.onrender.com
# machine-readable: add --json ; slower cold start: --timeout 120
```

## When to run

- After every merge that auto-deploys to Render (wait for the deploy to
  finish; the first request may also pay the ~1 minute free-tier
  cold start — the default 90s per-request timeout covers it).
- After any database/provider change, before claiming live proof:
  this run *is* that gate (it passed on the fresh Prisma store and
  again post-Phase-5b merge, 2026-12-29).
- After rotating any secret or changing Render/Prisma settings.
- When the demo "feels broken": the first FAIL line localises the layer.

Precondition: the deployment must be in anonymous-writable demo
mode. If OIDC sign-in is configured (`GT_OIDC_ISSUER`/`GT_OIDC_AUDIENCE`),
anonymous upload is 401 by design and this credential-less smoke
cannot pass — run it against the public demo, not a private workspace.

Do **not** loop it. One run is 3 queries + 1 tiny upload (2 on a
fresh library, where a second fact-free synthetic is added for the
scope-exclusion check); the synthetic
document is content-addressed, so reruns are duplicates, not copies.
Repeated runs still spend Gemini free-tier quota.

## Checks, in order

| # | Check | Pass means | Fail usually means |
|---|---|---|---|
| 1 | `health` | process up, `{"status": "ok"}` | deploy crashed / still waking (retry once after a minute) |
| 2 | `ready` | evidence store answers `SELECT 1` | Prisma store unreachable/allowance exhausted, `DATABASE_URL` wrong/missing |
| 3 | `documents` | library list loads | store reachable but schema/query broken |
| 4 | `upload` | synthetic PDF stored (or duplicate) | ingestion, embedding provider, or quota failure |
| 5 | `cited_query` | `ANSWERED`, smoke fact present, citation names the synthetic document | retrieval/generation/citation-verification regression |
| 6 | `decline` | absent fact → `ABSTAIN`, zero citations | abstention gate weakened — treat as release-blocking |
| 7 | `scope_exclusion` | smoke fact asked under another document's scope is not answered/cited from the smoke document | scope isolation leak — release-blocking |

Checks after a failure report `FAIL … not run: …` rather than skipping:
a partial run can never print `SMOKE PASS`.

## Exit codes

- `0` — every check passed (`SMOKE PASS`).
- `1` — at least one check failed (`SMOKE FAIL`); paste the output into
  the issue — it contains no secrets and no response bodies.
- `2` — usage error (missing/invalid `--base-url`); nothing was run.

## Failure playbook

1. `health` FAIL twice, minutes apart → Render dashboard: deploy logs,
   service suspended? Free tier never needs a card; do not upgrade.
2. `ready` FAIL with `health` PASS → Prisma console: operations/
   storage allowance, database status? Check the alert email first.
   The free tier hard-stops instead of billing; do not upgrade
   without the owner's explicit approval.
3. `upload` FAIL → Gemini quota (429) or provider outage; check the
   document's labelled state in the UI, retry later. Never re-upload in
   a loop — the pacer and retry path already bound this.
4. `cited_query`/`decline`/`scope_exclusion` FAIL → trust regression.
   Stop, open an issue with the smoke output, do not merge further
   phases on top until it is green again.
