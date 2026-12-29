"""Issue #94 Phase 5a: accounts core isolation matrix.

Owner vs other user vs anonymous across list/query/scope/broad/
decline/guidance/ingestion/retry/delete/export — zero leaks, and
cross-owner access indistinguishable from not-found. Identity is a
local double behind the verifier dependency; OIDC verification
itself is unit-tested with a real RSA-signed token.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from test_gt1_persistence import make_pdf_bytes
from test_gt2_retrieval import TopicEmbeddingProvider
from test_gt3_generation import FakeGenerationProvider

from groundtruth.api.app import (
    app,
    get_embedding_provider,
    get_generation_provider,
    get_identity_verifier,
    get_session_factory,
)
from groundtruth.api.auth import (
    AuthError,
    OIDCVerifier,
    check_write_rate,
    principal_for,
    reset_write_rate_limiter,
)
from groundtruth.evidence import jobs
from groundtruth.evidence.db import Base, create_session_factory

PUBLIC_PDF = make_pdf_bytes(
    [["GroundTruth stores uploaded documents as evidence."]]
)
ALICE_PDF = make_pdf_bytes(
    [["GroundTruth stores uploaded documents evidence aliceunique zebra."]]
)
BOB_PDF = make_pdf_bytes(
    [["GroundTruth stores uploaded documents evidence bobunique zebra."]]
)
QUESTION = "How does GroundTruth stores uploaded documents as evidence?"


class DoubleVerifier:
    """Local identity double: token string -> principal."""

    def verify(self, token):
        if token in {"alice-token", "bob-token"}:
            return principal_for("https://issuer.example", token.split("-")[0])
        raise AuthError("Invalid or expired sign-in token.")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt94.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    generation = FakeGenerationProvider()
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = (
        lambda: TopicEmbeddingProvider()
    )
    app.dependency_overrides[get_generation_provider] = lambda: generation
    app.dependency_overrides[get_identity_verifier] = lambda: None
    with TestClient(app) as test_client:
        # Seed the public demo corpus in legacy (unconfigured) mode.
        public = _upload(test_client, "public.pdf", PUBLIC_PDF)
        app.dependency_overrides[get_identity_verifier] = lambda: DoubleVerifier()
        alice = _upload(test_client, "alice.pdf", ALICE_PDF, "alice-token")
        bob = _upload(test_client, "bob.pdf", BOB_PDF, "bob-token")
        yield test_client, generation, factory, public, alice, bob
    app.dependency_overrides.clear()


def _upload(client, filename, pdf, token=None):
    response = client.post(
        "/api/v1/documents",
        files={"file": (filename, pdf, "application/pdf")},
        headers=auth(token) if token else {},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _ask(client, question=QUESTION, token=None, **scope):
    return client.post(
        "/api/v1/query",
        json={"question": question, **scope},
        headers=auth(token) if token else {},
    )


def test_workspaces_and_list_isolation(client):
    test_client, _gen, _factory, public, alice, bob = client
    anon = test_client.get("/api/v1/workspaces").json()
    assert anon["auth_configured"] is True
    assert anon["authenticated"] is False
    assert [w["workspace_id"] for w in anon["workspaces"]] == ["public-demo"]

    def listed_ids(token=None):
        response = test_client.get(
            "/api/v1/documents", headers=auth(token) if token else {}
        )
        assert response.status_code == 200
        return {doc["document_id"] for doc in response.json()}

    assert listed_ids() == {public["document_id"]}
    assert listed_ids("alice-token") == {
        public["document_id"],
        alice["document_id"],
    }
    assert listed_ids("bob-token") == {public["document_id"], bob["document_id"]}
    assert alice["workspace_id"] != "public-demo"
    assert alice["workspace_id"] != bob["workspace_id"]


def test_query_isolation_and_prompt_never_leaks(client):
    test_client, generation, _factory, _public, alice, _bob = client
    for token, forbidden in ((None, "aliceunique"), ("bob-token", "aliceunique")):
        generation.prompts.clear()
        body = _ask(test_client, token=token).json()
        assert forbidden not in str(body)
        assert alice["document_id"] not in {
            item["document_id"] for item in body["evidence"]
        }
        assert all(forbidden not in prompt for prompt in generation.prompts)
    own = _ask(
        test_client,
        token="alice-token",
        document_ids=[alice["document_id"]],
    ).json()
    assert own["decision"] == "ANSWERED"
    assert {item["document_id"] for item in own["evidence"]} == {
        alice["document_id"]
    }
    assert "aliceunique" in str(own["evidence"])


def test_scope_cross_owner_is_not_found_like_unknown(client):
    test_client, _gen, _factory, _public, alice, _bob = client
    cross = _ask(test_client, token="bob-token", document_ids=[alice["document_id"]])
    unknown = _ask(test_client, token="bob-token", document_ids=["0" * 32])
    assert cross.status_code == unknown.status_code == 404
    assert "alice" not in cross.text
    union = _ask(
        test_client,
        token="alice-token",
        document_ids=[alice["document_id"], _bob["document_id"]],
    )
    assert union.status_code == 404
    other_ws = _ask(
        test_client, token="bob-token", workspace_id=alice["workspace_id"]
    )
    assert other_ws.status_code == 404
    narrowed = _ask(
        test_client, token="alice-token", workspace_id="public-demo"
    ).json()
    assert alice["document_id"] not in {
        item["document_id"] for item in narrowed["evidence"]
    }


def test_guidance_broad_decline_do_not_leak_titles_or_closest(client):
    test_client, _gen, _factory, _public, alice, _bob = client
    guidance = _ask(test_client, "What do the documents say about?").json()
    assert guidance["decision"] == "GUIDANCE"
    assert "alice" not in str(guidance).lower().replace("aliceunique", "")
    assert set(guidance["guidance"]["documents"]) == {"public"}

    broad = _ask(test_client, "What does this say about evidence?").json()
    section_ids = {s["document_id"] for s in broad["broad"]["sections"]}
    assert alice["document_id"] not in section_ids
    assert "aliceunique" not in str(broad)

    decline = _ask(
        test_client, "What is the quantum banana smoothie recipe zebra?"
    ).json()
    assert "aliceunique" not in str(decline)
    assert "bobunique" not in str(decline)


def test_upload_rules_and_duplicate_namespacing(client):
    test_client, _gen, _factory, public, _alice, _bob = client
    anon = test_client.post(
        "/api/v1/documents",
        files={"file": ("x.pdf", PUBLIC_PDF, "application/pdf")},
    )
    assert anon.status_code == 401  # demo read-only once configured

    # Same content as the public doc, uploaded privately: different
    # id, not a duplicate, existence of the public copy not revealed
    # as a duplicate response.
    alice_copy = _upload(test_client, "copy.pdf", PUBLIC_PDF, "alice-token")
    assert alice_copy["document_id"] != public["document_id"]
    assert alice_copy["duplicate"] is False
    again = _upload(test_client, "copy.pdf", PUBLIC_PDF, "alice-token")
    assert again["document_id"] == alice_copy["document_id"]
    assert again["duplicate"] is True
    bob_copy = _upload(test_client, "copy.pdf", PUBLIC_PDF, "bob-token")
    assert bob_copy["document_id"] not in {
        public["document_id"],
        alice_copy["document_id"],
    }
    assert bob_copy["duplicate"] is False


def test_ingestion_status_retry_cross_owner_not_found(client):
    test_client, _gen, factory, _public, alice, _bob = client
    job, _created = jobs.create_ingestion_job(
        factory,
        document_id="a" * 32,
        version_id="a" * 32 + ":v1",
        filename="alice-large.pdf",
        chunks_total=10,
        workspace_id=alice["workspace_id"],
    )
    for token in (None, "bob-token"):
        headers = auth(token) if token else {}
        status = test_client.get(
            f"/api/v1/documents/{'a' * 32}/ingestion", headers=headers
        )
        assert status.status_code == 404
        assert "alice" not in status.text
        retry = test_client.post(
            f"/api/v1/documents/{'a' * 32}/ingestion/retry", headers=headers
        )
        assert retry.status_code == 404
    own = test_client.get(
        f"/api/v1/documents/{'a' * 32}/ingestion", headers=auth("alice-token")
    )
    assert own.status_code == 200
    assert job.workspace_id == alice["workspace_id"]


def test_delete_and_export_owner_only(client):
    test_client, _gen, _factory, public, alice, bob = client
    assert test_client.get("/api/v1/export").status_code == 401
    exported = test_client.get(
        "/api/v1/export", headers=auth("alice-token")
    ).json()
    exported_ids = {doc["document_id"] for doc in exported["documents"]}
    assert exported_ids == {alice["document_id"]}
    assert "aliceunique" in str(exported)
    assert "bobunique" not in str(exported)

    assert test_client.delete(
        f"/api/v1/documents/{alice['document_id']}"
    ).status_code == 401
    cross = test_client.delete(
        f"/api/v1/documents/{alice['document_id']}", headers=auth("bob-token")
    )
    assert cross.status_code == 404
    public_delete = test_client.delete(
        f"/api/v1/documents/{public['document_id']}",
        headers=auth("alice-token"),
    )
    assert public_delete.status_code == 404  # demo corpus not deletable
    own = test_client.delete(
        f"/api/v1/documents/{alice['document_id']}",
        headers=auth("alice-token"),
    )
    assert own.status_code == 200
    remaining = test_client.get(
        "/api/v1/documents", headers=auth("alice-token")
    ).json()
    assert alice["document_id"] not in {d["document_id"] for d in remaining}
    assert bob["document_id"] not in {d["document_id"] for d in remaining}


def test_invalid_token_never_downgrades_to_anonymous(client):
    test_client, *_rest = client
    response = test_client.get(
        "/api/v1/documents", headers=auth("forged-token")
    )
    assert response.status_code == 401
    response = test_client.get(
        "/api/v1/documents", headers={"Authorization": "Basic abc"}
    )
    assert response.status_code == 401


def test_write_rate_limit_unit_and_endpoint(client, monkeypatch):
    monkeypatch.setenv("GT_WRITE_RATE_LIMIT", "2")
    monkeypatch.setenv("GT_WRITE_RATE_WINDOW_SECONDS", "60")
    reset_write_rate_limiter()
    assert check_write_rate("k", now=1000.0)
    assert check_write_rate("k", now=1001.0)
    assert not check_write_rate("k", now=1002.0)
    assert check_write_rate("k", now=1061.0)  # window slides

    test_client, *_rest = client
    reset_write_rate_limiter()
    for _ in range(2):
        _upload(test_client, "alice.pdf", ALICE_PDF, "alice-token")
    limited = test_client.post(
        "/api/v1/documents",
        files={"file": ("alice.pdf", ALICE_PDF, "application/pdf")},
        headers=auth("alice-token"),
    )
    assert limited.status_code == 429
    reset_write_rate_limiter()


def test_oidc_verifier_real_signature_and_rejections(monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verifier = OIDCVerifier("https://issuer.example", "groundtruth-client")

    class FakeJWKClient:
        def get_signing_key_from_jwt(self, token):
            class Key:
                key = private_key.public_key()

            return Key()

    monkeypatch.setattr(verifier, "_client", lambda: FakeJWKClient())
    claims = {
        "iss": "https://issuer.example",
        "aud": "groundtruth-client",
        "sub": "user-123",
        "exp": 4102444800,
    }
    token = jwt.encode(claims, private_key, algorithm="RS256")
    principal = verifier.verify(token)
    assert principal.authenticated
    assert "user-123" not in principal.workspace_id

    wrong_aud = jwt.encode(
        {**claims, "aud": "other"}, private_key, algorithm="RS256"
    )
    with pytest.raises(AuthError):
        verifier.verify(wrong_aud)
    none_token = jwt.encode(claims, key="", algorithm="none")
    with pytest.raises(AuthError):
        verifier.verify(none_token)
    expired = jwt.encode({**claims, "exp": 1000}, private_key, algorithm="RS256")
    with pytest.raises(AuthError):
        verifier.verify(expired)


def test_additive_migration_existing_rows_become_public_demo(tmp_path):
    db_path = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE documents (id VARCHAR(128) PRIMARY KEY, "
                "title VARCHAR(500), source_type VARCHAR(50), "
                "source_uri TEXT, created_at DATETIME, metadata_json JSON)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO documents VALUES ('legacy1', 'Legacy', 'pdf', "
                "'legacy.pdf', NULL, '{}')"
            )
        )
    factory, _engine = create_session_factory(f"sqlite:///{db_path}")
    from groundtruth.evidence import store

    summaries = store.list_documents(factory)
    assert [s.document_id for s in summaries] == ["legacy1"]
    assert summaries[0].workspace_id == "public-demo"


def test_ui_honest_workspace_affordances():
    from pathlib import Path

    static = Path("src/groundtruth/api/static")
    html = (static / "index.html").read_text()
    js = (static / "app.js").read_text()
    assert 'id="workspace-badge"' in html
    assert 'id="export-button"' in html and "hidden" in html
    assert "/api/v1/workspaces" in js
    assert "authHeaders" in js
    # No fake login button: since #102 the sign-in area exists but
    # starts hidden and is only unhidden when the server reports a
    # configured Google sign-in (see test_gt102_browser_signin.py);
    # it is never offered as a dead control.
    assert 'id="login' not in html
    assert 'id="auth-area" class="auth-area" hidden' in html


def test_half_configured_oidc_fails_closed(client, monkeypatch):
    """Review B2: one GT_OIDC_* set must not silently stay legacy."""
    test_client, *_rest = client
    app.dependency_overrides[get_identity_verifier] = lambda: None
    monkeypatch.setenv("GT_OIDC_ISSUER", "https://accounts.google.com")
    monkeypatch.delenv("GT_OIDC_AUDIENCE", raising=False)
    state = test_client.get("/api/v1/workspaces").json()
    assert state["auth_configured"] is True
    assert state["auth_misconfigured"] is True
    assert state["workspaces"][0]["writable"] is False
    upload = test_client.post(
        "/api/v1/documents",
        files={"file": ("x.pdf", PUBLIC_PDF, "application/pdf")},
    )
    assert upload.status_code == 401  # not world-writable
    token = test_client.get("/api/v1/documents", headers=auth("alice-token"))
    assert token.status_code == 503
    # Public read still works.
    assert test_client.get("/api/v1/documents").status_code == 200


def test_oidc_discovery_supplies_jwks_uri(monkeypatch):
    """Review B1: Google's keys are not at <issuer>/.well-known/jwks.json;
    discovery must supply jwks_uri, issuer mismatch must fail."""
    import httpx

    verifier = OIDCVerifier("https://accounts.google.com", "client-id")
    assert verifier.jwks_url is None

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "issuer": "https://accounts.google.com",
                "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
            }

    monkeypatch.setattr(httpx, "get", lambda url, timeout: FakeResponse())
    assert (
        verifier._discover_jwks_url()
        == "https://www.googleapis.com/oauth2/v3/certs"
    )

    class WrongIssuer(FakeResponse):
        def json(self):
            return {
                "issuer": "https://evil.example",
                "jwks_uri": "https://evil.example/certs",
            }

    monkeypatch.setattr(httpx, "get", lambda url, timeout: WrongIssuer())
    from groundtruth.api.auth import AuthUnavailable

    with pytest.raises(AuthUnavailable):
        verifier._discover_jwks_url()


def test_export_includes_job_only_and_cache_no_store(client):
    test_client, _gen, factory, _public, alice, _bob = client
    jobs.create_ingestion_job(
        factory,
        document_id="b" * 32,
        version_id="b" * 32 + ":v1",
        filename="alice-pending.pdf",
        chunks_total=5,
        workspace_id=alice["workspace_id"],
    )
    response = test_client.get("/api/v1/export", headers=auth("alice-token"))
    assert response.headers.get("cache-control") == "no-store"
    exported = response.json()
    by_id = {doc["document_id"]: doc for doc in exported["documents"]}
    assert by_id["b" * 32]["status"] == "processing"
    assert by_id["b" * 32]["versions"] == []
    listed = test_client.get(
        "/api/v1/documents", headers=auth("alice-token")
    )
    assert listed.headers.get("cache-control") == "no-store"
