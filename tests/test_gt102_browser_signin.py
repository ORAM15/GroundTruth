"""Issue #102 Phase 5b: browser sign-in flow (Google Identity Services).

The server exposes the public sign-in config (provider, issuer,
client id — public identifiers, never a secret) via
/api/v1/workspaces ONLY when a Google issuer is fully configured and
a verifier will actually check the resulting token. Unconfigured,
half-configured, and non-Google deployments expose no sign-in
config, so the UI can never offer a login it cannot honour. The CSP
allows exactly the GIS origins Google documents, nothing wider.
Live sign-in is NOT claimed here: identity is a local double.
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from groundtruth.api.app import app, get_identity_verifier
from groundtruth.api.auth import (
    AuthError,
    OIDCVerifier,
    principal_for,
    public_sign_in_config,
)

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"
CLIENT_ID = "1234567890-example.apps.googleusercontent.com"


class DoubleVerifier:
    """Local identity double: one known token -> one principal."""

    def verify(self, token):
        if token == "alice-token":
            return principal_for("https://accounts.google.com", "alice")
        raise AuthError("Invalid or expired sign-in token.")


@pytest.fixture()
def client(monkeypatch):
    for name in ("GT_OIDC_ISSUER", "GT_OIDC_AUDIENCE", "GT_OIDC_JWKS_URL"):
        monkeypatch.delenv(name, raising=False)
    app.dependency_overrides[get_identity_verifier] = lambda: None
    with TestClient(app) as test_client:
        yield test_client, monkeypatch
    app.dependency_overrides.clear()


def _configure_google(monkeypatch, issuer="https://accounts.google.com"):
    monkeypatch.setenv("GT_OIDC_ISSUER", issuer)
    monkeypatch.setenv("GT_OIDC_AUDIENCE", CLIENT_ID)
    app.dependency_overrides[get_identity_verifier] = lambda: DoubleVerifier()


def test_unconfigured_exposes_no_sign_in_and_keeps_legacy_demo(client):
    test_client, _monkeypatch = client
    state = test_client.get("/api/v1/workspaces").json()
    assert state["auth_configured"] is False
    assert state["auth_misconfigured"] is False
    assert state["authenticated"] is False
    assert state["sign_in"] is None
    assert state["workspaces"][0]["writable"] is True
    assert public_sign_in_config() is None


def test_google_configured_exposes_public_client_id_only(client):
    test_client, monkeypatch = client
    _configure_google(monkeypatch)
    state = test_client.get("/api/v1/workspaces").json()
    assert state["auth_configured"] is True
    assert state["auth_misconfigured"] is False
    assert state["authenticated"] is False
    assert state["sign_in"] == {
        "provider": "google",
        "issuer": "https://accounts.google.com",
        "client_id": CLIENT_ID,
    }
    # Configured + anonymous = read-only public demo.
    assert state["workspaces"][0]["writable"] is False
    # No secret-shaped fields ride along.
    assert not any("secret" in key for key in state["sign_in"])


def test_scheme_less_google_issuer_normalizes(client):
    test_client, monkeypatch = client
    _configure_google(monkeypatch, issuer="accounts.google.com")
    state = test_client.get("/api/v1/workspaces").json()
    assert state["sign_in"]["issuer"] == "https://accounts.google.com"
    assert state["sign_in"]["client_id"] == CLIENT_ID


def test_scheme_less_google_issuer_verifier_actually_verifies(monkeypatch):
    """Review P1: advertising the scheme-less form is only honest if
    the verifier normalizes it too — discovery URL must have the
    scheme, and a real GIS token (iss with https) must verify and
    map to the same workspace as the https-configured form."""
    import httpx
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    verifier = OIDCVerifier("accounts.google.com", CLIENT_ID)
    assert verifier.issuer == "https://accounts.google.com"

    seen_urls = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "issuer": "https://accounts.google.com",
                "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
            }

    def fake_get(url, timeout):
        seen_urls.append(url)
        return FakeResponse()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert (
        verifier._discover_jwks_url()
        == "https://www.googleapis.com/oauth2/v3/certs"
    )
    assert seen_urls == [
        "https://accounts.google.com/.well-known/openid-configuration"
    ]

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class FakeJWKClient:
        def get_signing_key_from_jwt(self, token):
            class Key:
                key = private_key.public_key()

            return Key()

    monkeypatch.setattr(verifier, "_client", lambda: FakeJWKClient())
    token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": "user-123",
            "exp": 4102444800,
        },
        private_key,
        algorithm="RS256",
    )
    principal = verifier.verify(token)
    assert principal.authenticated
    assert principal.workspace_id == principal_for(
        "https://accounts.google.com", "user-123"
    ).workspace_id


def test_lookalike_google_issuer_gets_no_browser_flow(client):
    test_client, monkeypatch = client
    monkeypatch.setenv(
        "GT_OIDC_ISSUER", "https://accounts.google.com.evil.example"
    )
    monkeypatch.setenv("GT_OIDC_AUDIENCE", CLIENT_ID)
    app.dependency_overrides[get_identity_verifier] = lambda: DoubleVerifier()
    state = test_client.get("/api/v1/workspaces").json()
    assert state["sign_in"] is None
    assert public_sign_in_config() is None


@pytest.mark.parametrize(
    "env",
    [
        {"GT_OIDC_ISSUER": "https://accounts.google.com"},
        {"GT_OIDC_AUDIENCE": CLIENT_ID},
        {"GT_OIDC_JWKS_URL": "https://www.googleapis.com/oauth2/v3/certs"},
    ],
)
def test_half_configured_fails_closed_with_no_sign_in(client, env):
    test_client, monkeypatch = client
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    state = test_client.get("/api/v1/workspaces").json()
    assert state["auth_configured"] is True
    assert state["auth_misconfigured"] is True
    assert state["sign_in"] is None
    assert state["workspaces"][0]["writable"] is False
    assert public_sign_in_config() is None


def test_non_google_issuer_keeps_bearer_auth_but_no_browser_flow(client):
    test_client, monkeypatch = client
    monkeypatch.setenv("GT_OIDC_ISSUER", "https://issuer.example")
    monkeypatch.setenv("GT_OIDC_AUDIENCE", "groundtruth-client")
    app.dependency_overrides[get_identity_verifier] = lambda: DoubleVerifier()
    state = test_client.get("/api/v1/workspaces").json()
    assert state["auth_configured"] is True
    assert state["sign_in"] is None
    assert state["workspaces"][0]["writable"] is False


def test_no_sign_in_offered_when_no_verifier_would_check_the_token(client):
    """Env says Google but the verifier dependency is None (the token
    would be rejected): offering the button would be a fake login."""
    test_client, monkeypatch = client
    monkeypatch.setenv("GT_OIDC_ISSUER", "https://accounts.google.com")
    monkeypatch.setenv("GT_OIDC_AUDIENCE", CLIENT_ID)
    state = test_client.get("/api/v1/workspaces").json()
    assert state["sign_in"] is None


def test_authenticated_state_keeps_sign_in_config_for_sign_out_cycle(client):
    test_client, monkeypatch = client
    _configure_google(monkeypatch)
    state = test_client.get(
        "/api/v1/workspaces", headers={"Authorization": "Bearer alice-token"}
    ).json()
    assert state["authenticated"] is True
    assert state["sign_in"]["client_id"] == CLIENT_ID
    kinds = [w["kind"] for w in state["workspaces"]]
    assert kinds == ["public", "private"]


def test_invalid_token_is_401_never_silent_anonymous(client):
    test_client, monkeypatch = client
    _configure_google(monkeypatch)
    response = test_client.get(
        "/api/v1/workspaces", headers={"Authorization": "Bearer forged"}
    )
    assert response.status_code == 401


def test_csp_allows_exactly_the_documented_gis_origins(client):
    test_client, _monkeypatch = client
    for path in ("/", "/api/v1/workspaces"):
        response = test_client.get(path)
        csp = response.headers["content-security-policy"]
        directives = {
            part.strip().split(" ")[0]: part.strip()
            for part in csp.split(";")
            if part.strip()
        }
        assert directives["default-src"] == "default-src 'self'"
        assert "https://accounts.google.com/gsi/client" in directives["script-src"]
        assert "'unsafe-inline'" not in directives["script-src"]
        assert "'unsafe-eval'" not in csp
        assert directives["frame-src"] == "frame-src https://accounts.google.com/gsi/"
        assert (
            directives["connect-src"]
            == "connect-src 'self' https://accounts.google.com/gsi/"
        )
        assert (
            directives["style-src"]
            == "style-src 'self' https://accounts.google.com/gsi/style"
        )
        assert directives["object-src"] == "object-src 'none'"
        assert directives["frame-ancestors"] == "frame-ancestors 'none'"
        # Nothing wider than the GIS paths: no host wildcards, no
        # other Google hosts.
        assert "*.google" not in csp
        assert "googleapis.com" not in csp
        assert "accounts.google.com " not in csp.replace(
            "accounts.google.com/gsi", "accounts.google.com-gsi"
        )
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert (
            response.headers["cross-origin-opener-policy"]
            == "same-origin-allow-popups"
        )


def test_csp_does_not_silently_break_fastapi_docs_pages(client):
    """Swagger/ReDoc load their own CDN assets; the page CSP exempts
    exactly those two paths instead of breaking them."""
    test_client, _monkeypatch = client
    for path in ("/docs", "/redoc"):
        response = test_client.get(path)
        assert response.status_code == 200
        assert "content-security-policy" not in response.headers
    assert "content-security-policy" in test_client.get("/").headers


def test_csp_script_hash_matches_the_inline_theme_script(client):
    """The one inline script (theme before first paint) is allowed by
    hash, not 'unsafe-inline'. Editing it must force a policy update:
    this test recomputes the hash from index.html."""
    test_client, _monkeypatch = client
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    inline = re.findall(r"<script>(.*?)</script>", html, flags=re.DOTALL)
    assert len(inline) == 1
    digest = base64.b64encode(
        hashlib.sha256(inline[0].encode("utf-8")).digest()
    ).decode("ascii")
    csp = test_client.get("/").headers["content-security-policy"]
    assert f"'sha256-{digest}'" in csp


def test_ui_sign_in_area_hidden_until_server_configures_it():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'id="auth-area" class="auth-area" hidden' in html
    assert 'id="google-signin-button"' in html
    assert 'id="auth-status" class="auth-status" role="status"' in html
    assert 'id="sign-out-button" class="theme-toggle" hidden' in html
    # GIS is loaded lazily from the one documented URL, only through
    # the config-gated path — never in the static HTML.
    assert "accounts.google.com" not in html
    assert 'const GIS_SCRIPT_URL = "https://accounts.google.com/gsi/client";' in js
    assert "googleSignInConfig()" in js
    assert "ensureGoogleButton(signIn)" in js
    assert "renderButton" in js
    assert "auto_select: false" in js
    # No One Tap prompt: button only, no surprise popups.
    assert "accounts.id.prompt" not in js


def test_ui_token_lifecycle_and_neutral_signed_in_state():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    # Tab-scoped storage, cleared on sign-out / expiry / 401.
    assert 'const ID_TOKEN_STORAGE_KEY = "gt-id-token";' in js
    assert "window.sessionStorage.setItem(ID_TOKEN_STORAGE_KEY" in js
    assert "window.sessionStorage.removeItem(ID_TOKEN_STORAGE_KEY" in js
    assert "disableAutoSelect" in js
    assert "handleExpiredToken" in js
    # Review hardening: stale refreshes/401s must not resurrect a
    # signed-in UI or clear a fresh token; a failed workspace check
    # keeps last-known state instead of claiming "unconfigured";
    # sign-out/expiry clears private answers/inspector from screen.
    assert "workspaceRefreshGeneration" in js
    assert "storedIdToken() === sentToken" in js
    assert "Could not check your sign-in state just now" in js
    assert "clearPrivateOnScreenContent" in js
    assert "tokenExpiryMs" in js
    assert "Your sign-in expired" in js
    assert "Signed out — you are viewing the read-only public demo." in js
    # Neutral signed-in state: no email/name/claims rendered.
    assert "Signed in — uploads go to your private workspace." in js
    assert "claims.email" not in js
    assert "claims.name" not in js
    assert "claims.picture" not in js
    # textContent-only rule still holds for the whole file.
    assert "innerHTML" not in js
    assert "outerHTML" not in js
    assert "insertAdjacentHTML" not in js


def test_docs_describe_flow_built_live_proof_pending():
    privacy = (ROOT / "docs" / "PRIVACY_AND_RETENTION.md").read_text(
        encoding="utf-8"
    )
    limitations = (ROOT / "docs" / "release" / "LIMITATIONS.md").read_text(
        encoding="utf-8"
    )
    for text in (privacy, limitations):
        assert "https://groundtruth-nf8i.onrender.com" in text
    assert "GT_OIDC_ISSUER" in privacy
    assert "GT_OIDC_AUDIENCE" in privacy
    assert "Authorized JavaScript origin" in privacy
    assert "no client secret" in privacy.lower()
    assert "sessionStorage" in privacy
    # The old "flow not built" / "not yet proven live" claims must
    # be gone: live sign-in was proven 2026-12-29 (#104 docs
    # cleanup); consent screen published In production (#106).
    assert "browser sign-in flow is not built" not in limitations
    assert "not yet proven live" not in limitations
    assert "Live-proven 2026-12-29" in limitations
    assert "In production" in limitations
