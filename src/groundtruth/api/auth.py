"""Identity + workspace authorization core (issue #94, Phase 5a).

Model
-----
* Every document/job belongs to exactly one *workspace*.
* The public demo corpus lives in :data:`PUBLIC_WORKSPACE_ID` and is
  readable by anyone, signed in or not — no login to view/ask it.
* A signed-in user additionally owns one private workspace, derived
  deterministically from their OIDC ``(iss, sub)`` pair. Private rows
  are readable/writable only by that user; every data path filters by
  workspace in SQL, and cross-owner access is indistinguishable from
  "does not exist" (404, same error shape).
* Writes: a signed-in user's uploads go to their private workspace,
  never the public demo. Anonymous uploads keep the legacy demo
  behaviour ONLY while no identity provider is configured; once OIDC
  is configured the demo is read-only for anonymous callers and
  uploads require sign-in. That keeps today's public demo working
  until the owner completes the one provider console step, without
  ever faking a sign-in.

Identity is pluggable: :class:`OIDCVerifier` verifies bearer JWTs
against a provider's JWKS (free providers such as Google) behind env
config — ``GT_OIDC_ISSUER`` + ``GT_OIDC_AUDIENCE`` (optional
``GT_OIDC_JWKS_URL``; defaults to ``<issuer>/.well-known/jwks.json``
via OIDC discovery conventions used by major providers; set it
explicitly if the provider differs). Tests inject a local double via
the ``get_identity_verifier`` dependency. No secrets live in code:
issuer/audience are public identifiers, keys come from the provider.

Browser sign-in (issue #102, Phase 5b): when the configured issuer is
Google, :func:`public_sign_in_config` hands the UI the public client
id so it can load Google Identity Services and receive an ID token in
a JavaScript callback — no client secret, no redirect endpoint. Any
other issuer keeps bearer verification but gets no browser flow, and
an unconfigured or half-configured deployment exposes no sign-in
config at all (never a fake login button).
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import deque
from dataclasses import dataclass

PUBLIC_WORKSPACE_ID = "public-demo"

GOOGLE_ISSUER = "https://accounts.google.com"


class AuthUnavailable(Exception):
    """Identity provider unreachable/misconfigured: 503, not 401 —
    a genuine token must not be blamed for a JWKS fetch failure."""


class AuthError(Exception):
    """A presented credential is invalid. Never downgrade to anonymous:
    a bad token must fail loudly (401), not silently become a demo
    session with different data visibility."""


@dataclass(frozen=True)
class Principal:
    """Who is calling. ``workspace_id`` is the private workspace for a
    signed-in user, ``None`` for anonymous demo access."""

    subject: str | None = None
    issuer: str | None = None
    workspace_id: str | None = None

    @property
    def authenticated(self) -> bool:
        return self.workspace_id is not None

    @property
    def readable_workspace_ids(self) -> tuple[str, ...]:
        """Workspaces this principal may read: the public demo always,
        plus their own private workspace when signed in."""
        if self.workspace_id is None:
            return (PUBLIC_WORKSPACE_ID,)
        return (PUBLIC_WORKSPACE_ID, self.workspace_id)


ANONYMOUS = Principal()


def workspace_id_for(issuer: str, subject: str) -> str:
    """Deterministic private workspace id for an OIDC identity.

    Hashed so the raw subject (which may be an email-shaped stable id)
    never appears in document ids, URLs, or logs."""
    digest = hashlib.sha256(f"{issuer}\x00{subject}".encode()).hexdigest()
    return f"ws-{digest[:32]}"


def principal_for(issuer: str, subject: str) -> Principal:
    return Principal(
        subject=subject,
        issuer=issuer,
        workspace_id=workspace_id_for(issuer, subject),
    )


class OIDCVerifier:
    """Verify OIDC ID-token JWTs against the provider JWKS.

    Signature, issuer, audience, and expiry are all checked by PyJWT;
    ``sub`` is required. Algorithms are pinned to asymmetric ones —
    an ``alg=none`` or HMAC-confusion token can never verify. The
    JWKS URL comes from OIDC discovery
    (``<issuer>/.well-known/openid-configuration`` -> ``jwks_uri``)
    unless explicitly configured — providers do not all serve keys
    at a guessable path (Google's is on googleapis.com).
    """

    ALGORITHMS = ("RS256", "ES256")

    def __init__(self, issuer: str, audience: str, jwks_url: str | None = None):
        normalized = issuer.strip().rstrip("/")
        # Google documents its issuer both with and without the
        # scheme. Normalize the bare form once, here, so discovery
        # URL, accepted issuers, browser sign-in config, and the
        # workspace hash all agree — otherwise a scheme-less config
        # would render a sign-in button whose tokens can never
        # verify (discovery URL has no scheme, real GIS tokens carry
        # the https issuer). Review finding on issue #102.
        if normalized == GOOGLE_ISSUER.removeprefix("https://"):
            normalized = GOOGLE_ISSUER
        self.issuer = normalized
        self.audience = audience
        self.jwks_url = jwks_url
        self._jwk_client = None

    def _discover_jwks_url(self) -> str:
        import httpx

        url = f"{self.issuer}/.well-known/openid-configuration"
        try:
            response = httpx.get(url, timeout=10.0)
            response.raise_for_status()
            document = response.json()
        except Exception as exc:
            raise AuthUnavailable(
                "Sign-in provider is temporarily unavailable."
            ) from exc
        discovered_issuer = str(document.get("issuer", "")).rstrip("/")
        # Google documents iss both with and without the scheme;
        # accept either form of the configured issuer, nothing else.
        accepted = {self.issuer, self.issuer.removeprefix("https://")}
        if discovered_issuer not in accepted and (
            "https://" + discovered_issuer
        ) not in accepted:
            raise AuthUnavailable("Sign-in provider is misconfigured.")
        jwks_uri = document.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not jwks_uri.startswith("https://"):
            raise AuthUnavailable("Sign-in provider is misconfigured.")
        return jwks_uri

    def _client(self):
        if self._jwk_client is None:
            from jwt import PyJWKClient

            if self.jwks_url is None:
                self.jwks_url = self._discover_jwks_url()
            self._jwk_client = PyJWKClient(self.jwks_url, cache_keys=True)
        return self._jwk_client

    def verify(self, token: str) -> Principal:
        import jwt
        from jwt.exceptions import PyJWKClientError

        try:
            signing_key = self._client().get_signing_key_from_jwt(token)
        except AuthUnavailable:
            raise
        except PyJWKClientError as exc:
            # Unknown kid can be a forged token; a fetch failure is
            # provider trouble. PyJWT conflates them — treat network
            # wording as unavailable, the rest as invalid.
            message = str(exc).lower()
            if any(
                word in message
                for word in ("fetch", "connection", "timed out", "urlopen")
            ):
                raise AuthUnavailable(
                    "Sign-in provider is temporarily unavailable."
                ) from exc
            raise AuthError("Invalid or expired sign-in token.") from exc
        except Exception as exc:
            raise AuthUnavailable(
                "Sign-in provider is temporarily unavailable."
            ) from exc
        # Issuer: exact configured form, plus Google's documented
        # scheme-less variant of the same issuer. Workspace identity
        # always hashes the configured issuer, so both forms map to
        # the same private workspace.
        accepted_issuers = [self.issuer]
        bare = self.issuer.removeprefix("https://")
        if bare != self.issuer:
            accepted_issuers.append(bare)
        claims = None
        last_error: Exception | None = None
        for issuer in accepted_issuers:
            try:
                claims = jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=list(self.ALGORITHMS),
                    audience=self.audience,
                    issuer=issuer,
                    options={"require": ["exp", "iss", "aud", "sub"]},
                )
                break
            except jwt.InvalidTokenError as exc:
                last_error = exc
        if claims is None:
            raise AuthError("Invalid or expired sign-in token.") from last_error
        audience = claims.get("aud")
        # OIDC Core: multi-audience tokens must name the authorized
        # party, and it must be us.
        if (
            isinstance(audience, list)
            and len(audience) > 1
            and claims.get("azp") != self.audience
        ):
            raise AuthError("Invalid or expired sign-in token.")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise AuthError("Invalid or expired sign-in token.")
        return principal_for(self.issuer, subject)


_verifier_cache: dict[tuple[str, str, str], OIDCVerifier] = {}


def configured_verifier() -> OIDCVerifier | None:
    """The env-configured verifier, or ``None`` when sign-in is not
    configured (demo-only mode). Both issuer and audience are
    required; a half-configured provider must not half-enable auth."""
    issuer = os.getenv("GT_OIDC_ISSUER", "").strip()
    audience = os.getenv("GT_OIDC_AUDIENCE", "").strip()
    if not issuer or not audience:
        return None
    jwks_url = os.getenv("GT_OIDC_JWKS_URL", "").strip() or None
    key = (issuer, audience, jwks_url or "")
    if key not in _verifier_cache:
        _verifier_cache[key] = OIDCVerifier(issuer, audience, jwks_url)
    return _verifier_cache[key]


def auth_misconfigured() -> bool:
    """Some GT_OIDC_* set but the issuer/audience pair incomplete.

    Fail loud, never fail open: a typo'd env edit must not silently
    leave the demo world-writable (adversarial review B2). Callers
    treat this as configured-but-broken: demo read-only, token
    verification 503, surfaced in /api/v1/workspaces."""
    values = [
        os.getenv(name, "").strip()
        for name in ("GT_OIDC_ISSUER", "GT_OIDC_AUDIENCE", "GT_OIDC_JWKS_URL")
    ]
    return any(values) and not (values[0] and values[1])


def auth_configured() -> bool:
    return configured_verifier() is not None or auth_misconfigured()


def public_sign_in_config() -> dict[str, str] | None:
    """Public browser sign-in config for the UI, or ``None``.

    Only a fully configured Google issuer gets a browser flow: the UI
    loads Google Identity Services with ``client_id`` (the configured
    audience — a public identifier, not a secret) and receives an ID
    token whose ``iss``/``aud`` the verifier above already checks.
    Unconfigured, half-configured (fail closed, see
    :func:`auth_misconfigured`), or non-Google deployments return
    ``None`` so the UI renders no login control it cannot honour.
    Google documents the issuer both with and without the scheme;
    both forms map to the same config (and, via the verifier, the
    same private workspace)."""
    if auth_misconfigured():
        return None
    issuer = os.getenv("GT_OIDC_ISSUER", "").strip().rstrip("/")
    audience = os.getenv("GT_OIDC_AUDIENCE", "").strip()
    if not issuer or not audience:
        return None
    if issuer not in (GOOGLE_ISSUER, GOOGLE_ISSUER.removeprefix("https://")):
        return None
    return {
        "provider": "google",
        "issuer": GOOGLE_ISSUER,
        "client_id": audience,
    }


# --- Write-path rate limiting (issue #94) ---------------------------
# In-process sliding window per caller key (workspace when signed in,
# client IP otherwise). Sized for the free tier: embedding quota is
# already paced (#82); this bounds request churn (upload/delete/retry
# spam) that quota pacing alone does not. Single-process Render free
# tier makes an in-process limiter honest; it resets on restart and
# is documented as such. Env-tunable; tests raise it suite-wide the
# same way they raise the embedding pacer.

_RATE_LOCK = threading.Lock()
_RATE_HITS: dict[str, deque[float]] = {}


def _rate_limit() -> int:
    try:
        return max(1, int(os.getenv("GT_WRITE_RATE_LIMIT", "30")))
    except ValueError:
        return 30


def _rate_window() -> float:
    try:
        return max(1.0, float(os.getenv("GT_WRITE_RATE_WINDOW_SECONDS", "60")))
    except ValueError:
        return 60.0


def check_write_rate(key: str, *, now: float | None = None) -> bool:
    """Record one write attempt for ``key``; False when over budget."""
    return _check_rate("write:" + key, _rate_limit(), _rate_window(), now)


def check_pdf_tool_rate(key: str, *, now: float | None = None) -> bool:
    """PDF loves me server-tool budget (issue #112): protect/unlock/
    compress/repair/PDF-A-style/web-to-PDF do real CPU work (and one
    fetches a URL), so anonymous use is bounded per caller. Default
    20/min, env-tunable."""
    try:
        limit = max(1, int(os.getenv("GT_PDF_TOOL_RATE_LIMIT", "20")))
    except ValueError:
        limit = 20
    return _check_rate("pdftool:" + key, limit, _rate_window(), now)


def check_ai_tool_rate(key: str, *, now: float | None = None) -> bool:
    """PDF loves me AI budget (issue #116): summarizer/translate spend
    free-tier Gemini quota per run, so they get a tighter budget than
    the CPU tools. Default 6/min, env-tunable."""
    try:
        limit = max(1, int(os.getenv("GT_AI_TOOL_RATE_LIMIT", "6")))
    except ValueError:
        limit = 6
    return _check_rate("aitool:" + key, limit, _rate_window(), now)


def check_ai_global_rate(*, now: float | None = None) -> bool:
    """Global AI budget (issue #116 review): per-caller limits do not
    protect the shared free Gemini quota (also used by Q&A) across
    many callers, so AI tool runs also share one global budget.
    Default 30/min, env-tunable."""
    try:
        limit = max(1, int(os.getenv("GT_AI_GLOBAL_RATE_LIMIT", "30")))
    except ValueError:
        limit = 30
    return _check_rate("aitool:global", limit, _rate_window(), now)


def check_query_rate(key: str, *, now: float | None = None) -> bool:
    """Query budget: embedding+generation cost per question makes an
    unlimited query endpoint a quota-exhaustion surface even though
    it is a read. Default 120/min per caller, env-tunable."""
    try:
        limit = max(1, int(os.getenv("GT_QUERY_RATE_LIMIT", "120")))
    except ValueError:
        limit = 120
    return _check_rate("query:" + key, limit, _rate_window(), now)


def _check_rate(key: str, limit: int, window: float, now) -> bool:
    moment = time.monotonic() if now is None else now
    with _RATE_LOCK:
        # Prune expired keys so rotating caller keys cannot grow the
        # table without bound. Full scan only when the table is
        # large; hard cap refuses brand-new keys past it.
        if len(_RATE_HITS) > 1000:
            for stale in [
                k
                for k, hits in _RATE_HITS.items()
                if not hits or hits[-1] <= moment - window
            ]:
                del _RATE_HITS[stale]
            if key not in _RATE_HITS and len(_RATE_HITS) >= 10000:
                return False
        hits = _RATE_HITS.setdefault(key, deque())
        while hits and hits[0] <= moment - window:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(moment)
        return True


def reset_write_rate_limiter() -> None:
    with _RATE_LOCK:
        _RATE_HITS.clear()
