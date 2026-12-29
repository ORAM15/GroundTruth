# Database Alternatives & Migration Plan — Issue #100

> **Executed 2026-12-29:** the owner chose Prisma Postgres and the
> live store switched the same day (smoke + injection proof passed;
> Neon left untouched as rollback). This document is kept as the
> audit history behind that decision; its "waiting for reset / no
> switch made" framing describes the moment it was written.

Date checked: **2026-12-29**. Sources are official vendor docs/pricing
pages only, linked per claim. Anything not verified from an official
source is flagged **unverified** — do not treat it as fact.

## Why this exists (plain words)

GroundTruth's document store lives on Neon's free Postgres. Neon's
free plan includes **5 GB of public network transfer per project per
month**; when it runs out, the project's compute is **suspended until
the next monthly billing period** — data is not deleted and there is
no bill, but the app cannot reach its documents
([Neon plans](https://neon.com/docs/introduction/plans),
[Neon free-plan FAQ](https://neon.com/faqs/free-plan-limits-and-quotas)).
That is the "Neon reset" we are waiting for: the allowance refills at
the start of the next billing period (the exact date for this account
is in the Neon console Billing page; it was not in the alert email).

The burn that exhausted it was our own bug, fixed in #88 (every search
downloaded the whole library; now a search moves ≈5–50 KB). With that
fix, 5 GB ≈ 100,000 searches/month. So waiting is viable — but the
owner asked whether switching providers is better than waiting. This
document is that audit. **No switch has been made.** A switch needs
the owner's choice plus one console step only he can do (creating the
new database and pasting its connection string into Render).

## Recommendation

**Switch candidate: Prisma Postgres (free), Singapore region.**
It removes the failure mode we actually hit: data transfer is
**unmetered** ("no meter on what the database sends or receives"),
there is **no idle pause and no cold start**, storage is 2 GB,
pgvector is included on the free plan, no card is required, and
hitting its cap is a **hard stop, not a bill**
([Prisma free page](https://www.prisma.io/postgres/free-postgresql-hosting.md),
[Prisma FAQ](https://www.prisma.io/docs/postgres/faq)).

Its binding meter is different: **200,000 operations/month per
workspace** (shared across its databases; storage likewise), where
one operation is one SQL statement including `BEGIN`/`COMMIT`,
resetting on the 1st of the month; over the cap the database stops
accepting queries until the next month or an upgrade, with a one-time
24-hour window per workspace to export
([Prisma FAQ](https://www.prisma.io/docs/postgres/faq)).
For GroundTruth that is comfortable, with honest arithmetic
(code-inspected statement counts, unmeasured against Prisma): one
question ≈20–25 operations (document/scope lists, search's
dense/lexical/evidence queries, transaction markers, pool checkout
ping) — roughly 8,000–10,000 questions/month; a broad question
≈75–90. Ingestion inserts are batched per 100-chunk slice, so a
600-chunk document is likely a few hundred operations, plus UI
status polling every 3 s (~80/minute while ingesting). The sneaky
consumer is cold boots: if Render has spun down, each hourly check
boots the app, whose startup DDL checks cost ~25–45 statements —
worst case ~20,000–35,000/month (10–17% of the cap) from health
checks alone. Do not add per-minute keepalive polling (~43,000/month
for a bare `SELECT 1`, more with cold boots). Whether pooler
validation queries count is **unverified**; step 4 below checks real
usage after smoke, with a reassess threshold.

**Keep Neon as rollback/second home.** With #88's bounded queries its
5 GB/project is ample, overage is a no-bill hard stop, scale-to-zero
auto-wakes on the next query, and it is the known quantity. Do not
delete the Neon project when switching; rollback is pasting the old
connection string back into Render.

**Not recommended here:** Supabase (same 5 GB egress meter — cached
and uncached allowances, grace period before restrictions — plus free
projects **pause after ~7 days of low activity and need manual
dashboard restore** — a demo-day risk; it offers a Mumbai region if
latency ever matters more)
([Supabase egress](https://supabase.com/docs/guides/platform/egress),
[Supabase pausing](https://supabase.com/docs/guides/platform/free-project-pausing));
Aiven (good backups and included networking, but free services **may
power off when idle** with no documented auto-wake, `max_connections`
is 20, no connection pooling on free)
([Aiven free tier](https://aiven.io/docs/products/postgresql/concepts/pg-free-tier));
Render Postgres (**expires 30 days after creation, deleted 14 days
later**, no free backups)
([Render free docs](https://render.com/docs/free));
Railway (one shared $5 credit meters RAM/CPU/egress/backups together —
least predictable) ([Railway free plan](https://docs.railway.com/pricing/free-plan)),
Koyeb (5 compute-hours/month and a card pre-authorization hold)
([Koyeb pricing](https://www.koyeb.com/pricing)), Nile (paid overage
by design on free) ([Nile pricing](https://www.thenile.dev/pricing)),
Xata (trial, not a permanent free tier), Tembo (managed Postgres shut
down in 2025) ([Tembo](https://www.tembo.io/postgres)). Note Render's
own outbound-bandwidth meter still applies to app traffic whichever
database provider is chosen
([Render outbound bandwidth](https://render.com/docs/outbound-bandwidth)).

**Quota evasion is rejected.** Creating duplicate Neon accounts to
reset the allowance runs against Neon's acceptable-use anti-bypass
language ([Neon AUP](https://neon.com/docs/security/acceptable-use-policy));
separate *projects* inside one account each having their own 5 GB is
documented normal structure, but rotating projects to dodge a cap we
caused would still be gaming the meter — and unnecessary after #88.
A legitimate provider switch is fine. The same stance applies to
Prisma: its operations/storage allowances are per workspace, and
spinning up extra workspaces to multiply them would be the same
evasion. Keeping Neon as an untouched rollback is not evasion.

## Comparison (free tiers, checked 2026-12-29)

| Provider | Storage | Transfer / meter | Pause | Expiry | Card |
|---|---|---|---|---|---|
| Neon (current) | 1 GB/project | 5 GB/project/month, hard stop, no bill | scale-to-zero, auto-wakes | none, data kept | no |
| **Prisma Postgres** | 2 GB | **unmetered transfer**; 200k SQL ops/month, hard stop | **none** | none once claimed | no |
| Supabase | 500 MB/project | 5 GB egress (org-level), restrictions, no bill | ~7 days idle, **manual restore** | restorable 1 year | unverified |
| Aiven | 1 GB | networking included, cap unverified | may power off idle, manual restart | none | no |
| Render Postgres | 1 GB | 5 GB outbound workspace, then billed/suspended | — | **30 days, then deleted** | avoid attaching one |

pgvector: available on all of the above
([Neon](https://neon.com/docs/extensions/pgvector),
[Prisma](https://www.prisma.io/postgres/free-postgresql-hosting.md),
[Supabase](https://supabase.com/docs/guides/database/extensions/pgvector),
[Aiven](https://aiven.io/docs/products/postgresql/howto/use-pgvector)).
Backups on free: Prisma PITR 12 h, no daily backups; Aiven automated
backups (retention unverified); Supabase and Render none. Our demo
corpus is synthetic and re-ingestable, so backups are not decisive.

## Code portability audit (this repo)

Verdict: **portable by changing `DATABASE_URL` only.** There is no
Neon-specific logic in `src/` — no hostname checks, no provider APIs.
On first start against an empty Postgres the app creates the pgvector
extension (if absent), all five tables, and additive columns itself
(`src/groundtruth/evidence/db.py`); the vector column is dimensionless
and there is no ANN index to rebuild. Ranking SQL is standard
Postgres/pgvector; JSON columns use no JSON operators.

Hardening added in this PR (app behaviour preserved; connection
settings change as listed — pool capped at 10 per process, prepared
statements off, 15 s connect timeout, explicit search_path):

- `DATABASE_URL` paste whitespace is stripped before scheme rewrite.
- Postgres engine (psycopg-v3 URLs only; other drivers untouched):
  bounded pool (5 + 5 = 10 connections per process, inside Aiven's
  20 cap — note deploy overlap briefly doubles this), 15 s connect
  timeout (a paused DB fails fast instead of hanging startup),
  `prepare_threshold=None` so prepared statements cannot be stranded
  by a transaction-mode pooler, and `search_path=public,extensions`
  (merged with, never clobbering, operator `options` in the URL) so
  pgvector resolves whether the app created it in `public` or a
  provider pre-installed it in an `extensions` schema. Caveat: the
  `options` startup parameter itself can be rejected by strict
  transaction poolers (PgBouncer/Supavisor) — use a **direct or
  session-pooler endpoint**, which the app needs anyway because it
  runs DDL checks on every boot. For Prisma that means the direct
  host string, not the pooled one; its 45 direct connections fit
  our pool of 10.
- Extension creation is check-first: if pgvector already exists
  (admin pre-enabled), the app does not attempt `CREATE EXTENSION`
  with a role that may lack the privilege; if it exists in a schema
  outside the search_path, startup fails with explicit guidance
  instead of a bare type error.

Operator conditions for any provider: use the owner/admin role
connection string (needs `CREATE` on `public` and extension rights on
a fresh DB), paste a plain libpq URI (no Prisma-style
`?pgbouncer=true` params, which libpq rejects), and prefer a direct
or session-pooler endpoint (Supabase direct is IPv6-only on free;
its session pooler is the IPv4 route from Render).

## Migration plan (owner steps, plain language)

Effort: ~15 minutes of owner console time; no code change beyond
this PR. Demo data is synthetic and disposable, so we re-ingest
rather than copy rows (also avoids exporting from suspended Neon,
which is impossible until reset anyway). **Scope warning:** any
private-workspace documents (Phase 5 accounts) live in the same Neon
store — switching strands them there, new uploads land on the new
store, and rollback would orphan those. Switch only while private
data is empty/disposable, or plan a row copy after Neon resets.
Finish or abandon in-flight ingestion jobs first.

1. **Owner:** in the Prisma console, create and **claim** a free
   Postgres database (unclaimed instant databases are deleted after
   72 hours) — no card, and do not attach a payment method (the
   hard-stop guarantee assumes none). Pick the region **closest to
   the Render service's region** (shown in Render settings; region
   choice is fixed at creation, and every question makes ~10
   sequential DB round trips). Copy the **direct** connection string
   (direct host, not the pooled host — the app runs DDL checks on
   boot). **Never paste it in chat, shell commands, or screenshots.**
2. **Owner:** first copy the current Neon `DATABASE_URL` from Render
   into your password manager (rollback depends on it; Render may
   mask it later). Then Render dashboard → GroundTruth service →
   Environment → replace `DATABASE_URL` with the new string → save
   (service restarts). Schema and pgvector extension auto-create.
3. **Agent:** run the smoke script
   (`python3 scripts/smoke_test.py --base-url https://groundtruth-nf8i.onrender.com`,
   see `POST_DEPLOY_SMOKE.md`) — health, ready, documents, synthetic
   upload, cited query, decline, scope exclusion.
4. **Agent:** re-upload the synthetic demo documents, re-run the
   Phase 2 live proof, then check Prisma console operation usage:
   smoke + re-ingestion should land in the low thousands of
   operations. **If it shows >5,000, stop and reassess** the budget
   before declaring the switch done.
5. **Rollback if anything fails:** owner pastes the old Neon
   `DATABASE_URL` back into Render; nothing else changes. Keep the
   Neon project untouched until the new store has passed smoke +
   a few days of use.

Risks: Prisma operations counting of pooler/validation queries is
unverified (mitigated by step 4's usage check); provider terms can
change (re-check this doc's date before acting); a fresh empty
library means demo documents must be re-ingested before the demo
looks populated (Gemini free quota cost, paced ingestion).

## Egress/operations budget after a switch

With #88 bounds (search ≈5–50 KB, broad ≤300 KB, ingestion ≈40 KB
written per chunk): on Neon/Supabase 5 GB ≈ 100k searches/month —
ample. On Prisma transfer is unmetered and the budget is statements:
questions ≈20–25 operations each (broad ≈75–90), a 600-chunk
ingestion likely a few hundred plus status polling, hourly checks
720/month warm but up to ~20,000–35,000/month if every check cold-boots
— still under 200,000/month at demo scale, with cold-boot DDL checks
the item to watch. Gemini free quota remains the first ceiling either way
(`PERF_COST_BUDGET.md`).

## Unverified (official sources silent or ambiguous)

Supabase card requirement and 500 MB quota scope; Aiven free region
list, idle power-off period/auto-wake, backup retention, egress
ceiling; Prisma storage-overage behaviour, pooler prepared-statement
mode, whether validation queries count as operations, fair-use
limits behind "unlimited" transfer; Neon's exact reset date for this
account (console-only).
