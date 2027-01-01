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

## PDF loves me tools (issues #108, #110, #112)

The `/pdf-loves-me` tools (merge, split/extract, remove, organize,
rotate, image to PDF, PDF to JPG, page numbers, watermark, crop,
edit, sign, redact, fill forms, compare, extract text/Markdown,
metadata, scan, copy pages) run entirely in the visitor's browser
with vendored open-source libraries (pdf-lib, PDF.js). Files picked
there are never uploaded to this server, never stored, and never
sent to a third party; closing the tab discards them. This is
deliberately different from Q&A uploads above. In-browser guards:
50 MB per file, 100 MB total, 2,000 pages; password-protected PDFs
cannot be opened by these in-browser tools (unlock a copy first).

Secure/optimize tools (issue #112: protect, unlock, compress,
repair, PDF/A-style, web-to-PDF) and Office/HTML conversion tools
(issue #114: Word/Excel/PowerPoint both ways, Office to PDF, HTML
to PDF) run on the server instead, because pdf-lib cannot
encrypt/decrypt, web fetching needs a server, and Office parsing
needs server libraries. OCR PDF (issue #114) runs in the browser
(vendored Tesseract.js; engine/language data download from this
site on first use, scanned file never uploads). PDF to
Word/Excel (OCR) upload only the browser-extracted text, in
memory, not stored. AI Summarizer/Translate (issue #116) likewise
keep the PDF in the browser and send only extracted/pasted text to
GroundTruth and Google Gemini, in memory, not stored or logged
(60-page/60,000-character cap, tighter rate limit); the UI warns
against personal/sensitive documents. Workflow browser steps never
upload; its server steps follow the labelled-upload contract.
They are labelled as uploading in the UI. The file and any password
exist only in memory for one request: never stored in the database
or on disk, never logged (tool observability is tool/status/byte/
page counts and timing only — no filename, password, URL, or
content). Guards: 25 MB, 1,000 pages, stream/image expansion caps,
per-caller rate limit, `Cache-Control: no-store`. Web-to-PDF only
fetches public http/https addresses on standard ports, blocks
private/loopback/link-local/metadata addresses including DNS
answers and redirect targets, connects to the validated IP (TLS
still verifies the hostname), caps size/time/redirects, and sends
no cookies or credentials. Scan camera access is requested
only on the visitor's tap; video stays on-device and only captured
photos are used in-tab. Signatures (drawn/typed/uploaded) likewise
never leave the tab, and are visual e-signature images, not
cryptographic digital signatures.

## Sign-in configuration (live since 2026-12-29)

Sign-in is standard OIDC bearer-token verification against the
provider's JWKS — no paid auth service, no secrets in the repo.
The browser flow (issue #102) is Google Identity Services: when the
deployment is configured with the Google issuer, the server hands
the UI the public client id via `/api/v1/workspaces`, the UI loads
Google's sign-in script (only then — unconfigured deployments never
contact Google and show no login control), and Google returns an ID
token to a JavaScript callback. There is no client secret and no
redirect endpoint in this flow; the client id is a public
identifier, and the server verifies the token's signature, issuer,
audience, and expiry on every API call.

To enable live sign-in, the owner creates a free Google OAuth
client (Google Cloud Console → Google Auth Platform → Clients →
Create client → Application type **Web application**), adds the
deployment origin as an **Authorized JavaScript origin**
(`https://groundtruth-nf8i.onrender.com` for the public demo; no
authorized redirect URI is needed for the callback flow), and sets
on the deployment (Render → Environment):

- `GT_OIDC_ISSUER` — `https://accounts.google.com`
- `GT_OIDC_AUDIENCE` — the Google client id
  (`<numbers>-<random>.apps.googleusercontent.com`)
- `GT_OIDC_JWKS_URL` — optional; defaults to OIDC discovery
  (`<issuer>/.well-known/openid-configuration` -> `jwks_uri`)

Do not put the Google client secret anywhere: this flow never uses
it. The owner completed that step on 2026-12-29 and live sign-in
was proven end to end the same day (sign-in, private synthetic
upload, cited answer, sign-out isolation; anonymous API shows only
public documents). The Google consent screen was then published
**In production** (External; homepage and the public `/privacy`
page, issue #104, registered; basic scopes only), so any Google
account can sign in. Immediate sign-out clearing was live
re-proven the same day without a reload. The `/privacy` page's
plain-language text is consistent with this document. A
non-Google issuer keeps bearer-token verification but gets no
browser flow.

The web UI stores the ID token in `sessionStorage` (`gt-id-token`,
tab-scoped: gone when the tab closes) and attaches it to API calls.
Token contents are never rendered — no email, name, or picture; the
signed-in state is a neutral line plus the server-driven workspace
badge. Sign-out clears the token and immediately clears private
documents, selection, conversation, and the evidence inspector from
the screen (issue #104) before returning to the read-only demo
view; an expired or rejected token is cleared the same way, with a
plain-words message. Sign-out ends the GroundTruth session only —
it does not sign the browser out of Google itself, so on a shared
device also sign out of Google (or close the tab, which drops the
tab-scoped token).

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
