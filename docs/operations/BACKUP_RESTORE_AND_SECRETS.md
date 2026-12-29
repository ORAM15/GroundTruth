# Backup/Restore Drill + Secrets Rotation (issue #96)

**Drill executed live 2026-12-29** against the Prisma Postgres
store (details below). **No secret value ever goes in this repo,
an issue, a PR, or chat.** Connection strings and API keys live
only in Render environment settings and the owner's password
manager. Neon is left untouched as rollback for the 2026-12-29
provider switch; it is no longer the live store.

## Prisma point-in-time-restore drill (executed 2026-12-29)

Goal: prove, once, that the evidence store can be restored —
before it ever matters. Free-tier features only; if a step needs
a paid plan, stop and record that instead of upgrading.

Free-tier reality: Prisma Postgres free includes point-in-time
recovery (PITR) with a **12-hour window** and **no daily
backups**. A restore older than 12 hours is not possible on this
tier — that ceiling is stated in `docs/release/LIMITATIONS.md`
and `docs/release/FINAL_VERIFICATION.md`, not discovered during
an incident. Documents are also re-uploadable source PDFs and
embeddings are recomputable, so re-ingestion is the deeper
fallback.

What was done on 2026-12-29:

1. **Baseline:** production database `groundtruth` (Prisma
   Postgres free, Singapore) healthy; public library held the 3
   synthetic demo documents.
2. **Restore to a new database:** Prisma console PITR restored
   production to a **new** database named
   `groundtruth-drill-20261229` at the 16:30 IST point in time.
   Production was never overwritten.
3. **Verify:** the drill database was Ready in ~2 minutes and
   its `documents` table held **3 rows** — correct for that point
   in time (before the later private-workspace upload). The live
   app stayed healthy throughout.
4. **Clean up:** the drill database was deleted after
   verification; production untouched.

Result: **PASS.** Restore works on the free tier within the
12-hour PITR window.

### Repeating the drill

1. Note the baseline document count the demo UI shows (counts
   only — never a connection string).
2. Prisma console → the production database → restore /
   point-in-time recovery → restore to a **new** database named
   `drill-YYYYMMDD`, choosing a point inside the 12-hour window.
   Never restore over production during a drill.
3. Wait for Ready; check row counts in the drill database
   (`SELECT count(*) FROM documents;`) against the baseline for
   that point in time.
4. Confirm the live app is still healthy (`/health`, `/ready`).
5. Record date, point in time, counts, and result in the
   tracking issue; delete the drill database afterwards.

Cadence: after any material schema change, after any provider
switch, and at least once per release cycle. The 2026-12-29 run
satisfies the Phase 6 gate.

## Secrets rotation checklist

Rotate on suspicion of exposure, after sharing access, or yearly —
whichever comes first. Order matters: new secret live and verified
*before* the old one is revoked, so the demo never breaks mid-rotation.

| Secret | Where it lives | Rotate by |
|---|---|---|
| `GEMINI_API_KEY` | Render env; Google AI Studio | Create new key in AI Studio → set in Render → redeploy → smoke test → delete old key in AI Studio |
| `DATABASE_URL` (Prisma Postgres) | Render env; Prisma console | Create fresh database credentials/a replacement database in the Prisma console → update Render env with the new direct connection string (paste console→Render directly, never via chat) → redeploy → smoke test → only then retire the old database |
| OIDC config (`GT_OIDC_ISSUER`/`GT_OIDC_AUDIENCE`) | Render env | Not a secret (JWKS verification, no client secret in code); changing provider = update both values → redeploy → sign-in check + smoke test |
| GitHub access | owner's account | Review authorised apps/tokens; remove anything unrecognised; 2FA stays on |

After any rotation:

- [ ] Smoke test PASS against the live URL (runbook:
      `POST_DEPLOY_SMOKE.md`).
- [ ] Old secret revoked/deleted at the provider, not just replaced.
- [ ] No secret value in git history, issues, PRs, logs, or chat —
      if one ever lands there, treat it as exposed and rotate again.
- [ ] Rotation date + which secret (never the value) noted in the
      tracking issue.
