# Backup/Restore Drill + Secrets Rotation (issue #96)

Runbooks only — the drill itself runs after the Neon transfer reset,
when the store answers again. **No secret value ever goes in this
repo, an issue, a PR, or chat.** Connection strings and API keys live
only in Render environment settings and the owner's password manager.

## Neon backup/restore drill

Goal: prove, once, that the evidence store can be restored — before
it ever matters. Free-tier features only; if a step needs a paid
plan, stop and record that instead of upgrading.

1. **Note the baseline.** In the Neon console, record project name,
   branch, database size, and the document/chunk counts the demo UI
   shows. Screenshot or write down counts only — never the connection
   string.
2. **Create a restore branch.** Neon console → Branches → create a
   branch from the current state (or a point-in-time within the
   free retention window the console shows). Name it
   `drill-YYYY-MM-DD`. This branch is the restore target; production
   is never overwritten during a drill.
3. **Verify the branch.** Connect a local shell using the branch
   connection string pasted **directly into an environment variable**
   (never into a file in this repo), then check row counts:
   `SELECT count(*) FROM documents;` / `chunks` / `chunk_embeddings` tables.
   Counts must match the baseline from step 1.
4. **Verify behaviour, not just rows.** Point a *local* GroundTruth
   instance at the branch (`DATABASE_URL` env only) and run
   `python3 scripts/smoke_test.py --base-url http://localhost:8000`.
   All checks must PASS against restored data.
5. **Record and clean up.** Write the date, baseline counts, branch
   name, and smoke result into the tracking issue. Delete the drill
   branch afterwards so free-tier branch/storage limits stay clean.
6. **If restore is impossible on free tier**, record exactly which
   step the console blocked and fall back to: documents are
   re-uploadable source PDFs, embeddings are recomputable — the
   recovery path is re-ingestion, paced, with the transfer budget in
   `PERF_COST_BUDGET.md` respected. That is an honest limitation,
   stated here rather than discovered during an incident.

Cadence: once after the reset (Phase 6 gate), then whenever the
schema changes materially.

## Secrets rotation checklist

Rotate on suspicion of exposure, after sharing access, or yearly —
whichever comes first. Order matters: new secret live and verified
*before* the old one is revoked, so the demo never breaks mid-rotation.

| Secret | Where it lives | Rotate by |
|---|---|---|
| `GEMINI_API_KEY` | Render env; Google AI Studio | Create new key in AI Studio → set in Render → redeploy → smoke test → delete old key in AI Studio |
| `DATABASE_URL` (Neon password) | Render env; Neon console | Reset role password in Neon → update Render env with the new connection string (paste console→Render directly) → redeploy → smoke test |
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
