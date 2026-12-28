# Privacy, workspaces, and retention (issue #94)

## Workspaces

- **Public demo workspace** (`public-demo`): the synthetic demo corpus.
  Anyone can view and ask it without signing in. Never put personal
  files here.
- **Private workspace**: one per signed-in user, derived from their
  OIDC identity. Uploads by a signed-in user land here and are
  readable, searchable, retryable, deletable, and exportable only by
  that user. Every data path (list, query, scope, broad sections,
  decline closest-passage, guidance titles, inspector passage,
  ingestion status/retry, delete, export) filters by workspace in
  SQL; another user's document is indistinguishable from a document
  that does not exist.
- While no identity provider is configured, the deployment is
  demo-only: anonymous uploads keep the legacy demo behaviour and the
  UI shows no login. Once a provider is configured, anonymous access
  becomes read-only demo and uploads require sign-in.

## Sign-in configuration (the one owner step for live sign-in)

Sign-in is standard OIDC bearer-token verification against the
provider's JWKS — no paid auth service, no secrets in the repo.
To enable it, the owner creates a free OAuth/OIDC client with a
provider (e.g. Google) and sets on the deployment:

- `GT_OIDC_ISSUER` — provider issuer URL
- `GT_OIDC_AUDIENCE` — the client id / audience tokens are issued for
- `GT_OIDC_JWKS_URL` — optional; defaults to OIDC discovery
  (`<issuer>/.well-known/openid-configuration` -> `jwks_uri`)

The web UI attaches an ID token from `sessionStorage`
(`gt-id-token`) when a provider integration has stored one;
completing the provider's browser sign-in flow (client id + redirect
URI registration in the provider console) is the remaining owner
step before live sign-in can be proven. Until then, isolation is
proven locally/CI with identity doubles — sign-in is never faked.

## Third-party processing

Private does not mean never leaving the server: chunk text is sent
to the configured embedding provider (Gemini free tier) at ingest,
and the question plus retrieved private evidence passages are sent
to the generation provider to compose an answer. Only passages
retrieved for that question are sent, and only for the asker's own
workspace plus the public demo. Do not upload documents whose
contents must not reach that provider.

Changing `GT_OIDC_ISSUER` after users have private workspaces
orphans them (workspace ids derive from issuer + subject) — treat
the issuer as permanent once live. A half-configured provider
(only one of issuer/audience set) fails closed: demo read-only,
sign-in 503, surfaced in `/api/v1/workspaces`.

## Retention

- Private documents are kept until the owner deletes them
  (`DELETE /api/v1/documents/{id}` removes document, versions,
  chunks, embeddings, and the ingestion job in one transaction).
- Export (`GET /api/v1/export`) returns the owner's documents, chunk
  texts, and lineage as JSON. Embeddings are derived data and are
  not exported.
- There is no automatic expiry in this slice; deletion is immediate
  and complete within the evidence store. Backups (Phase 6 drill)
  may retain deleted rows until backup rotation — stated honestly
  rather than promised away.
- Query observability logs carry counts/timings only: no question
  text, document text, titles, or ids (issue #92), so logs are not
  a side channel for private content.
- Write paths (upload, retry, delete, export) are rate-limited per
  caller in-process (`GT_WRITE_RATE_LIMIT` per
  `GT_WRITE_RATE_WINDOW_SECONDS`, default 30/60s), sized to the free
  tier; the limiter resets on restart (single-process deployment).
  Anonymous callers are keyed by client IP as seen by the app; behind
  a proxy that does not forward the real IP they share one bucket —
  set the server's forwarded-allow-ips for the deployment topology.
  Queries are likewise rate-limited (`GT_QUERY_RATE_LIMIT`, default
  120/min) and private workspaces have a document cap
  (`GT_PRIVATE_WORKSPACE_MAX_DOCUMENTS`, default 200). Export loads
  the owner's workspace into one JSON response (job-only failed
  documents included, named with their status); very large
  workspaces export slowly — a streaming export is future work.
