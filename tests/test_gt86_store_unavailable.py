"""Issue #86: evidence-store outage must surface as honest 503.

Live 2026-12-27: every DB-backed endpoint returned plain 500 while
/health and /ready reported fine, because /ready only checked that
DATABASE_URL was set and DB operational errors were unhandled. These
tests pin: documents/query/ingestion -> 503 with a plain message (no
internals) when the store raises a connection-level error, /ready
really probes the store, and a healthy store still serves normally.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from groundtruth.api.app import app, get_session_factory
from groundtruth.evidence.db import Base


def _unreachable_factory():
    raise OperationalError("SELECT 1", {}, Exception("connection refused"))


@pytest.fixture()
def down_client():
    app.dependency_overrides[get_session_factory] = lambda: _unreachable_factory
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture()
def up_client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt86.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    app.dependency_overrides[get_session_factory] = lambda: factory
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
    app.dependency_overrides.clear()


def test_documents_list_503_not_500_when_store_unreachable(down_client):
    response = down_client.get("/api/v1/documents")
    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]
    assert "connection refused" not in response.text


def test_query_503_not_500_when_store_unreachable(down_client):
    response = down_client.post(
        "/api/v1/query",
        json={"question": "hello", "document_ids": ["some-document-id"]},
    )
    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]


def test_ingestion_status_503_not_500_when_store_unreachable(down_client):
    response = down_client.get("/api/v1/documents/some-document-id/ingestion")
    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]


def test_ready_503_when_store_unreachable(down_client):
    response = down_client.get("/ready")
    assert response.status_code == 503


def test_ready_200_and_documents_serve_when_store_healthy(up_client):
    assert up_client.get("/ready").status_code == 200
    response = up_client.get("/api/v1/documents")
    assert response.status_code == 200
    assert response.json() == []
