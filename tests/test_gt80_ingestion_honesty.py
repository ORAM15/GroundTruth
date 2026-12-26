"""Issue #80: ingestion honesty — extraction proof + explicit states.

Every known-bad upload class yields a named state with a plain-words
reason (never a generic 500, never parser/provider internals), the
document list surfaces stored/processing/failed honestly, and stored
page/chunk counts provably match the real PDF. Rejected files are not
persisted, so the public demo library accumulates no junk rows and
needs no cleanup/delete endpoint for them.
"""

from __future__ import annotations

import importlib
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_gt1_persistence import FakeEmbeddingProvider, make_pdf_bytes
from test_gt2_retrieval import TopicEmbeddingProvider
from test_gt3_generation import FakeGenerationProvider

app_module = importlib.import_module('groundtruth.api.app')
import groundtruth.ingestion.pdf as pdf_module
from groundtruth.api.app import (
    app,
    get_embedding_provider,
    get_generation_provider,
    get_session_factory,
)
from groundtruth.evidence import jobs
from groundtruth.evidence.db import Base, ChunkEmbeddingRow, ChunkRow, DocumentRow

# Five pages: text, text, blank (scanned-like), heading+text, text.
FIVE_PAGE_PDF = make_pdf_bytes(
    [
        ["Alpha page one line about evidence.", "Alpha page one second line."],
        ["Beta page two line about citations."],
        [],
        ["CHAPTER 3", "Gamma page four line about retrieval."],
        ["Delta page five line about abstention."],
    ]
)
NO_TEXT_PDF = make_pdf_bytes([[], [], []])
HEADING_ONLY_PDF = make_pdf_bytes([["CHAPTER 1"], ["SECTION 2"]])
ONE_PAGE_PDF = make_pdf_bytes([["GroundTruth stores uploaded documents as evidence."]])


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt80.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    fake = FakeEmbeddingProvider()
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: fake
    app.dependency_overrides[get_generation_provider] = lambda: FakeGenerationProvider()
    with TestClient(app) as test_client:
        yield test_client, fake, factory
    app.dependency_overrides.clear()


def upload(client, payload, filename="notes.pdf", content_type="application/pdf"):
    return client.post(
        "/api/v1/documents", files={"file": (filename, payload, content_type)}
    )


def listed(client):
    response = client.get("/api/v1/documents")
    assert response.status_code == 200
    return response.json()


# --------------------------------------------------------------------------
# Multipage extraction proof
# --------------------------------------------------------------------------


def test_multipage_counts_match_the_real_pdf(client):
    test_client, _fake, factory = client
    response = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "stored"
    assert body["pages"] == 5
    # The blank page is counted as a page but not as a text page:
    # extraction coverage is explicit, never silently sampled.
    assert body["pages_with_text"] == 4
    # 2 + 1 + 0 + 1 (heading is a section, not a chunk) + 1 lines.
    assert body["chunks"] == 5

    session = factory()
    try:
        chunks = session.query(ChunkRow).order_by(ChunkRow.ordinal).all()
        assert [c.page_start for c in chunks] == [1, 1, 2, 4, 5]
        assert [c.page_end for c in chunks] == [1, 1, 2, 4, 5]
    finally:
        session.close()

    rows = listed(test_client)
    assert len(rows) == 1
    assert rows[0]["status"] == "stored"
    assert rows[0]["reason"] is None
    assert rows[0]["pages"] == 5
    assert rows[0]["pages_with_text"] == 4
    assert rows[0]["chunk_count"] == 5


def test_duplicate_upload_is_explicit_and_deterministic(client):
    test_client, fake, factory = client
    first = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    assert first.status_code == 200
    calls = fake.calls
    # Same content under a different name: same document, said plainly.
    second = upload(test_client, FIVE_PAGE_PDF, filename="renamed-copy.pdf")
    assert second.status_code == 200
    body = second.json()
    assert body["state"] == "duplicate"
    assert body["duplicate"] is True
    assert "already stored" in body["reason"]
    assert body["document_id"] == first.json()["document_id"]
    assert body["chunks"] == first.json()["chunks"] == 5
    assert fake.calls == calls  # no re-embedding a duplicate
    assert len(listed(test_client)) == 1
    session = factory()
    try:
        assert session.query(DocumentRow).count() == 1
        assert session.query(ChunkRow).count() == 5
    finally:
        session.close()


# --------------------------------------------------------------------------
# Explicit rejection states
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload,filename,content_type,status_code,state",
    [
        (b"hello", "note.txt", "text/plain", 415, "unsupported_type"),
        (b"plain text, renamed", "fake.pdf", "application/pdf", 415, "not_a_pdf"),
        (b"", "empty.pdf", "application/pdf", 400, "empty_file"),
        (b"%PDF-1.4\n" + b"garbage" * 50, "broken.pdf", "application/pdf", 422, "malformed_pdf"),
    ],
)
def test_known_bad_uploads_get_named_states(
    client, payload, filename, content_type, status_code, state
):
    test_client, _fake, _factory = client
    response = upload(test_client, payload, filename=filename, content_type=content_type)
    assert response.status_code == status_code
    body = response.json()
    assert body["status"] == "rejected"
    assert body["state"] == state
    assert body["filename"] == filename
    assert body["reason"] == body["detail"]
    assert len(body["reason"]) > 20  # plain words, not a code
    # Rejected files persist nothing: no junk row, no cleanup needed.
    assert listed(test_client) == []


def test_malformed_reason_leaks_no_parser_internals(client):
    test_client, _fake, _factory = client
    response = upload(test_client, b"%PDF-1.4\n" + b"\x00\x01garbage" * 100)
    assert response.status_code == 422
    reason = response.json()["reason"]
    for internal in ("PdfReadError", "pypdf", "EOF", "Traceback", "xref"):
        assert internal not in reason


def test_no_text_pdf_is_honest_about_ocr(client):
    test_client, _fake, _factory = client
    response = upload(test_client, NO_TEXT_PDF, filename="scan.pdf")
    assert response.status_code == 422
    body = response.json()
    assert body["state"] == "no_extractable_text"
    assert body["pages"] == 3
    assert body["pages_with_text"] == 0
    assert "OCR is not enabled" in body["reason"]
    assert "Nothing was stored" in body["reason"]
    assert listed(test_client) == []


def test_heading_only_pdf_is_not_called_no_text(client):
    test_client, _fake, _factory = client
    response = upload(test_client, HEADING_ONLY_PDF, filename="headings.pdf")
    assert response.status_code == 422
    body = response.json()
    assert body["state"] == "no_searchable_text"
    assert body["pages_with_text"] == 2
    assert listed(test_client) == []


def test_encrypted_pdf_gets_its_own_state(client):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("secret-password")
    buffer = BytesIO()
    writer.write(buffer)
    test_client, _fake, _factory = client
    response = upload(test_client, buffer.getvalue(), filename="locked.pdf")
    assert response.status_code == 422
    body = response.json()
    assert body["state"] == "encrypted_pdf"
    assert "password" in body["reason"].lower()
    assert listed(test_client) == []


def test_oversized_upload_rejected_by_streamed_cap(client, monkeypatch):
    test_client, _fake, _factory = client
    monkeypatch.setattr(app_module, "MAX_UPLOAD_BYTES", 1024)
    response = upload(test_client, b"%PDF-1.4\n" + b"0" * 4096)
    assert response.status_code == 413
    body = response.json()
    assert body["state"] == "file_too_large"
    assert "25 MB" in body["reason"]
    assert listed(test_client) == []


def test_too_many_pages_rejected_before_extraction(client, monkeypatch):
    test_client, _fake, _factory = client
    monkeypatch.setattr(pdf_module, "MAX_PAGES", 2)
    response = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    assert response.status_code == 413
    body = response.json()
    assert body["state"] == "too_many_pages"
    assert body["pages"] == 5
    assert listed(test_client) == []


# --------------------------------------------------------------------------
# List surfaces processing / failed honestly; never searchable
# --------------------------------------------------------------------------


def test_list_surfaces_processing_and_failed_with_plain_reasons(client):
    test_client, _fake, factory = client
    assert upload(test_client, ONE_PAGE_PDF, filename="alpha.pdf").status_code == 200
    jobs.create_ingestion_job(
        factory,
        document_id="p" * 32,
        version_id="p" * 32 + ":v1",
        filename="big-processing.pdf",
        chunks_total=250,
    )
    jobs.create_ingestion_job(
        factory,
        document_id="f" * 32,
        version_id="f" * 32 + ":v1",
        filename="broken-failed.pdf",
        chunks_total=120,
    )
    jobs.update_ingestion_job(
        factory,
        "f" * 32,
        status="failed",
        error="Gemini embedding request failed: secret-internal-detail",
    )
    jobs.create_ingestion_job(
        factory,
        document_id="i" * 32,
        version_id="i" * 32 + ":v1",
        filename="interrupted.pdf",
        chunks_total=90,
    )
    jobs.update_ingestion_job(
        factory,
        "i" * 32,
        status="failed",
        error="Ingestion was interrupted (the service restarted).",
    )

    by_name = {row["filename"]: row for row in listed(test_client)}
    assert by_name["alpha.pdf"]["status"] == "stored"
    processing = by_name["big-processing.pdf"]
    assert processing["status"] == "processing"
    assert processing["chunks_total"] == 250
    assert "not searchable yet" in processing["reason"]
    failed = by_name["broken-failed.pdf"]
    assert failed["status"] == "failed"
    assert "upload the document again" in failed["reason"]
    assert "secret-internal-detail" not in failed["reason"]
    assert "interrupted" in by_name["interrupted.pdf"]["reason"]


def test_failed_document_cannot_be_scoped_or_sectioned(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt80-broad.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: TopicEmbeddingProvider()
    app.dependency_overrides[get_generation_provider] = lambda: FakeGenerationProvider()
    try:
        with TestClient(app) as test_client:
            assert upload(test_client, ONE_PAGE_PDF, filename="alpha.pdf").status_code == 200
            jobs.create_ingestion_job(
                factory,
                document_id="f" * 32,
                version_id="f" * 32 + ":v1",
                filename="ghost.pdf",
                chunks_total=10,
            )
            jobs.update_ingestion_job(factory, "f" * 32, status="failed", error="boom")

            # Scoping to a job-only failed id is an explicit 404,
            # never a silent widening to the whole library.
            scoped = test_client.post(
                "/api/v1/query",
                json={
                    "question": "What does this say about evidence?",
                    "document_ids": ["f" * 32],
                },
            )
            assert scoped.status_code == 404

            # A library-wide broad answer sections only the stored
            # document and names the failed one as not searched.
            broad = test_client.post(
                "/api/v1/query",
                json={"question": "What does this say about evidence?"},
            )
            assert broad.status_code == 200, broad.text
            body = broad.json()
            sections = body["broad"]["sections"]
            assert [s["title"] for s in sections] == ["alpha"]
            assert "ghost" in body["scope"]["excluded_documents"]
    finally:
        app.dependency_overrides.clear()


# --------------------------------------------------------------------------
# UI markers (structural, per existing pattern; textContent-only)
# --------------------------------------------------------------------------


def test_ui_renders_states_honestly():
    static = Path(app_module.__file__).parent / "static"
    js = (static / "app.js").read_text()
    html = (static / "index.html").read_text()
    # Rejection titles per state, reason shown verbatim via textContent.
    for state in (
        "unsupported_type",
        "not_a_pdf",
        "empty_file",
        "file_too_large",
        "too_many_pages",
        "malformed_pdf",
        "encrypted_pdf",
        "no_extractable_text",
        "no_searchable_text",
    ):
        assert state in js
    assert "No extractable text" in js
    # Status labels + reason line; checkbox only for stored rows.
    assert '"Processing"' in js and '"Failed"' in js and '"Stored"' in js
    assert '"doc-reason"' in js
    assert 'status === "stored"' in js
    assert "doc-card-not-searchable" in js
    # Size policy + OCR honesty visible before upload.
    assert "25 MB" in html and "2,000 pages" in html
    assert "no extractable text" in html
    # No markup injection path for API/document strings.
    assert "innerHTML" not in js


# --------------------------------------------------------------------------
# Adversarial-review regressions: no masquerade, no retry trap, no leak
# --------------------------------------------------------------------------


class _FailingEmbeddingProvider(FakeEmbeddingProvider):
    def embed(self, texts):
        raise app_module.EmbeddingError("provider secret detail", status_code=400)


def test_failed_then_small_reupload_failure_is_not_a_retry_trap(client):
    """B1: reset-to-processing must be undone when the sync retry fails."""
    test_client, _fake, factory = client
    first = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    document_id = first.json()["document_id"]
    jobs.create_ingestion_job(
        factory, document_id=document_id, version_id=f"{document_id}:v1",
        filename="five.pdf", chunks_total=5,
    )
    jobs.update_ingestion_job(factory, document_id, status="failed", error="boom")
    # Embeddings incomplete, so the resume genuinely needs the provider.
    session = factory()
    try:
        session.query(ChunkEmbeddingRow).delete()
        session.commit()
    finally:
        session.close()
    app.dependency_overrides[get_embedding_provider] = lambda: _FailingEmbeddingProvider()
    try:
        retry = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
        assert retry.status_code == 502
        assert "secret" not in retry.json()["detail"]
    finally:
        app.dependency_overrides[get_embedding_provider] = lambda: FakeEmbeddingProvider()
    rows = listed(test_client)
    assert rows[0]["status"] == "failed"  # not stuck "processing"
    # And a healthy retry really works.
    again = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    assert again.status_code == 200
    assert again.json()["chunks"] == 5
    assert listed(test_client)[0]["status"] == "stored"


def test_partial_rows_never_masquerade_as_duplicate(client):
    """B2: incomplete stored rows are deleted and re-ingested fully."""
    test_client, _fake, factory = client
    first = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    document_id = first.json()["document_id"]
    session = factory()
    try:
        chunks = session.query(ChunkRow).order_by(ChunkRow.ordinal).all()
        for chunk in chunks[2:]:
            session.delete(chunk)
        session.commit()
    finally:
        session.close()
    jobs.create_ingestion_job(
        factory, document_id=document_id, version_id=f"{document_id}:v1",
        filename="five.pdf", chunks_total=5,
    )
    jobs.update_ingestion_job(factory, document_id, status="failed", error="boom")
    again = upload(test_client, FIVE_PAGE_PDF, filename="five.pdf")
    assert again.status_code == 200
    assert again.json()["state"] == "stored"
    assert again.json()["chunks"] == 5
    row = listed(test_client)[0]
    assert row["status"] == "stored" and row["chunk_count"] == 5


def test_ingestion_endpoint_never_echoes_raw_job_error(client):
    """B3: the listed id must not unlock internal error text."""
    test_client, _fake, factory = client
    jobs.create_ingestion_job(
        factory, document_id="f" * 32, version_id="f" * 32 + ":v1",
        filename="ghost.pdf", chunks_total=10,
    )
    jobs.update_ingestion_job(
        factory, "f" * 32, status="failed",
        error="SQLAlchemyError: INSERT ... parameters={'text': 'secret chunk'}",
    )
    body = test_client.get(f"/api/v1/documents/{'f' * 32}/ingestion").json()
    assert "secret chunk" not in (body["error"] or "")
    assert "upload the document again" in body["error"]


def test_unscoped_answer_never_claims_all_documents_with_failed_row(tmp_path):
    """B4 + S1: scope header names excluded docs; a broad question
    naming the failed document declines instead of answering from
    a different one."""
    engine = create_engine(f"sqlite:///{tmp_path}/gt80-scope.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: TopicEmbeddingProvider()
    app.dependency_overrides[get_generation_provider] = lambda: FakeGenerationProvider()
    try:
        with TestClient(app) as test_client:
            assert upload(test_client, ONE_PAGE_PDF, filename="alpha.pdf").status_code == 200
            jobs.create_ingestion_job(
                factory, document_id="f" * 32, version_id="f" * 32 + ":v1",
                filename="ghost.pdf", chunks_total=10,
            )
            jobs.update_ingestion_job(factory, "f" * 32, status="failed", error="boom")

            answer = test_client.post(
                "/api/v1/query",
                json={"question": "What does the document say about evidence?"},
            ).json()
            assert answer["scope"]["all_documents"] is False
            assert "ghost" in answer["scope"]["excluded_documents"]
            assert "all documents" not in answer["scope"]["label"].split("(")[0]

            guidance = test_client.post(
                "/api/v1/query", json={"question": "summarize everything"}
            ).json()
            assert guidance["scope"]["all_documents"] is False
            assert "ghost" in guidance["scope"]["excluded_documents"]

            named = test_client.post(
                "/api/v1/query",
                json={"question": "What does ghost say about evidence?"},
            ).json()
            assert named["decision"] == "ABSTAIN"
            assert "ghost" in named["scope"]["excluded_documents"]
    finally:
        app.dependency_overrides.clear()


def test_zero_chunk_and_succeeded_job_only_rows_are_failed_not_stored(client):
    """S2 + S4: stored means searchable; lost documents surface."""
    test_client, _fake, factory = client
    from groundtruth.evidence.db import DocumentRow

    session = factory()
    try:
        session.add(DocumentRow(
            id="z" * 32, title="empty-legacy", source_type="pdf",
            source_uri="empty-legacy.pdf", metadata_json={"filename": "empty-legacy.pdf"},
        ))
        session.commit()
    finally:
        session.close()
    jobs.create_ingestion_job(
        factory, document_id="s" * 32, version_id="s" * 32 + ":v1",
        filename="lost.pdf", chunks_total=10,
    )
    jobs.update_ingestion_job(factory, "s" * 32, status="succeeded", chunks_done=10)
    by_name = {row["filename"]: row for row in listed(test_client)}
    assert by_name["empty-legacy.pdf"]["status"] == "failed"
    assert by_name["lost.pdf"]["status"] == "failed"


def test_content_type_variants_and_long_filename(client):
    """S7: real PDFs are not false-rejected; huge names cannot 500."""
    test_client, _fake, _factory = client
    response = upload(
        test_client, ONE_PAGE_PDF, filename="a.pdf",
        content_type="Application/PDF; charset=binary",
    )
    assert response.status_code == 200
    long_name = "x" * 600 + ".pdf"
    response = upload(test_client, FIVE_PAGE_PDF, filename=long_name)
    assert response.status_code == 200
    assert len(response.json()["filename"]) <= 500
