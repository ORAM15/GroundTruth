"""Issue #82: ingestion jobs survive restart.

Contract under test:
* Large uploads stage every chunk row in Postgres before the 202, so
  a restart mid-embedding leaves an honestly-interrupted, resumable
  job — never stuck ``processing``, never silently searchable.
* Retry (API + UI) and re-upload resume only the missing slices;
  completed slices are never re-embedded.
* One process-wide quota pacer bounds embeds across workers
  (<=100/60s, fake clock), and retries book quota too.
* Transient provider failures back off exponentially; exhausted
  retries land in explicit ``failed`` with a plain-words retry path.
* The unauthenticated retry endpoint is atomic, capped, cooled down,
  and only resumes fully staged failed jobs.
"""

from __future__ import annotations

import importlib
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_gt1_persistence import upload
from test_gt11_async_ingest import (
    BIG_PDF,
    ConstantEmbeddingProvider,
    _row_counts,
    _unlimited_pacer,
    _wire,
)

app_module = importlib.import_module("groundtruth.api.app")
from groundtruth.api.app import app, get_embedding_provider
from groundtruth.domain.models import Document
from groundtruth.evidence import jobs, store
from groundtruth.evidence.db import (
    ChunkEmbeddingRow,
    IngestionJobRow,
    create_session_factory,
)
from groundtruth.evidence.embeddings import EmbeddingError
from groundtruth.evidence.pacing import QuotaPacer, reset_shared_pacer, shared_pacer
from groundtruth.ingestion.pdf import PdfLoader, StructureAwareChunker


@pytest.fixture()
def client(tmp_path, monkeypatch):
    fake = ConstantEmbeddingProvider()
    factory = _wire(tmp_path, fake, "gt82.db")
    _unlimited_pacer(monkeypatch)
    with TestClient(app) as test_client:
        yield test_client, fake, factory
    app.dependency_overrides.clear()


class SimulatedProcessDeath(BaseException):
    """Process death mid-job: caught by neither cleanup nor failure
    handling, leaving the job ``processing`` with partial embeddings."""


class KillerProvider(ConstantEmbeddingProvider):
    def embed(self, texts):
        self.calls += 1
        self.batch_sizes.append(len(texts))
        if self.calls > 1:
            raise SimulatedProcessDeath("process died during slice 2")
        return [[1.0] * 8 for _ in texts]


def _capture_schedule(monkeypatch):
    captured: list[dict] = []

    def capture(background_tasks, fn, *args, **kwargs):
        captured.append({"fn": fn, "args": args, "kwargs": kwargs})

    monkeypatch.setattr(app_module, "schedule_ingestion", capture)
    return captured


def _interrupted_big_upload(test_client, factory, monkeypatch):
    """Upload BIG_PDF, kill the worker after slice 1, run startup
    recovery. Returns document_id in the interrupted/failed state."""
    captured = _capture_schedule(monkeypatch)
    app.dependency_overrides[get_embedding_provider] = lambda: KillerProvider()
    response = upload(test_client, BIG_PDF, filename="big.pdf")
    assert response.status_code == 202
    document_id = response.json()["document_id"]
    with pytest.raises(SimulatedProcessDeath):
        captured[0]["fn"](*captured[0]["args"], **captured[0]["kwargs"])
    assert jobs.get_ingestion_job(factory, document_id).status == "processing"
    assert jobs.recover_stale_processing_jobs(factory) == 1
    return document_id


def _staged_failed_job(factory, *, retry_count=0):
    """A fully staged failed job, built directly (no upload)."""
    parsed = PdfLoader().load_bytes(BIG_PDF, filename="big.pdf")
    document_id = parsed.content_hash[:32]
    version = StructureAwareChunker().chunk(parsed, f"{document_id}:v1")
    document = Document(
        document_id=document_id,
        title=parsed.title,
        source_type="pdf",
        source_uri=parsed.source_uri,
        created_at=datetime.now(UTC),
        metadata={"filename": "big.pdf", "pages": parsed.page_count},
        versions=(version,),
    )
    jobs.create_ingestion_job(
        factory,
        document_id=document_id,
        version_id=version.version_id,
        filename="big.pdf",
        chunks_total=len(version.chunks),
    )
    store.stage_document_chunks(factory, document, version)
    jobs.update_ingestion_job(
        factory, document_id, status="failed", error="boom", retry_count=retry_count
    )
    return document_id, version


# --------------------------------------------------------------------------
# Simulated restart -> interrupted -> Retry resumes missing slices only
# --------------------------------------------------------------------------


def test_restart_interrupts_then_retry_resumes_missing_slices(
    client, monkeypatch
):
    test_client, _fake, factory = client
    document_id = _interrupted_big_upload(test_client, factory, monkeypatch)

    status = test_client.get(f"/api/v1/documents/{document_id}/ingestion").json()
    assert status["status"] == "failed"  # never stuck processing
    assert status["error"].startswith(jobs.INTERRUPTED_ERROR_PREFIX)
    assert status["chunks_done"] == 100
    assert status["chunks_total"] == 250
    assert status["retryable"] is True
    counts = _row_counts(factory)
    assert counts["chunks"] == 250  # staged before the 202
    assert counts["embeddings"] == 100  # completed slice kept

    listed = test_client.get("/api/v1/documents").json()
    assert listed[0]["status"] == "failed"  # never masquerades as stored
    assert listed[0]["retryable"] is True
    assert listed[0]["chunks_done"] == 100

    # Not searchable while failed: no evidence/citation from it.
    answer = test_client.post(
        "/api/v1/query",
        json={
            "question": "What does async ingestion evidence line 42 say?",
            "document_ids": [document_id],
        },
    ).json()
    assert answer["citations"] == []
    assert answer["evidence"] == []

    # Retry with a healthy provider: only the missing 150 chunks embed.
    healthy = ConstantEmbeddingProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: healthy
    captured = _capture_schedule(monkeypatch)
    retry = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert retry.status_code == 202
    assert retry.json()["status"] == "processing"
    assert retry.json()["retry_count"] == 1
    assert len(captured) == 1
    captured[0]["fn"](*captured[0]["args"], **captured[0]["kwargs"])

    assert healthy.batch_sizes == [100, 50]  # slice 1 NOT re-embedded
    job = jobs.get_ingestion_job(factory, document_id)
    assert job.status == "succeeded"
    assert job.chunks_done == 250
    assert _row_counts(factory)["embeddings"] == 250
    listed = test_client.get("/api/v1/documents").json()
    assert listed[0]["status"] == "stored"
    assert listed[0]["retryable"] is False

    # A succeeded job cannot be retried again.
    again = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert again.status_code == 409
    assert "already stored" in again.json()["detail"]


def test_reupload_after_interruption_resumes_missing_slices(client, monkeypatch):
    test_client, _fake, factory = client
    document_id = _interrupted_big_upload(test_client, factory, monkeypatch)

    healthy = ConstantEmbeddingProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: healthy
    captured = _capture_schedule(monkeypatch)
    response = upload(test_client, BIG_PDF, filename="big.pdf")
    assert response.status_code == 202
    assert response.json()["document_id"] == document_id
    captured[0]["fn"](*captured[0]["args"], **captured[0]["kwargs"])
    assert healthy.batch_sizes == [100, 50]
    assert jobs.get_ingestion_job(factory, document_id).status == "succeeded"
    assert _row_counts(factory)["embeddings"] == 250


def test_duplicate_upload_during_processing_spawns_no_second_worker(
    client, monkeypatch
):
    test_client, _fake, _factory = client
    captured = _capture_schedule(monkeypatch)
    first = upload(test_client, BIG_PDF, filename="big.pdf")
    second = upload(test_client, BIG_PDF, filename="big.pdf")
    assert first.status_code == second.status_code == 202
    assert first.json()["document_id"] == second.json()["document_id"]
    assert len(captured) == 1  # exactly one worker


# --------------------------------------------------------------------------
# Retry endpoint abuse surface
# --------------------------------------------------------------------------


def test_retry_abuse_cases(client, monkeypatch):
    test_client, _fake, factory = client
    captured = _capture_schedule(monkeypatch)

    # Unknown document.
    missing = test_client.post("/api/v1/documents/nope/ingestion/retry")
    assert missing.status_code == 404

    # Legacy failed job with nothing staged: honest re-upload path,
    # and the attempt does not burn the retry cap.
    jobs.create_ingestion_job(
        factory,
        document_id="legacy-doc",
        version_id="legacy-doc:v1",
        filename="legacy.pdf",
        chunks_total=250,
    )
    jobs.update_ingestion_job(factory, "legacy-doc", status="failed", error="boom")
    legacy = test_client.post("/api/v1/documents/legacy-doc/ingestion/retry")
    assert legacy.status_code == 409
    assert "upload the document again" in legacy.json()["detail"]
    assert jobs.get_ingestion_job(factory, "legacy-doc").retry_count == 0
    assert captured == []

    # Processing job: idempotent 202, no second worker.
    document_id, _version = _staged_failed_job(factory)
    jobs.update_ingestion_job(factory, document_id, status="processing", error=None)
    processing = test_client.post(
        f"/api/v1/documents/{document_id}/ingestion/retry"
    )
    assert processing.status_code == 202
    assert processing.json()["status"] == "processing"
    assert captured == []

    # Cap exhausted.
    jobs.update_ingestion_job(
        factory,
        document_id,
        status="failed",
        error="boom",
        retry_count=jobs.MAX_JOB_RETRIES,
    )
    exhausted = test_client.post(
        f"/api/v1/documents/{document_id}/ingestion/retry"
    )
    assert exhausted.status_code == 409
    assert "Retry limit reached" in exhausted.json()["detail"]
    assert captured == []

    # Cooldown: a just-claimed retry that failed again cannot be
    # re-triggered immediately.
    jobs.update_ingestion_job(factory, document_id, retry_count=0)
    claimed = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert claimed.status_code == 202
    assert len(captured) == 1
    jobs.update_ingestion_job(factory, document_id, status="failed", error="boom")
    cooled = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert cooled.status_code == 429
    assert "wait a minute" in cooled.json()["detail"]
    assert len(captured) == 1  # no extra worker


def test_claim_retry_is_atomic(client):
    _test_client, _fake, factory = client
    document_id, _version = _staged_failed_job(factory)
    _job, first = jobs.claim_retry(factory, document_id)
    _job, second = jobs.claim_retry(factory, document_id)
    assert (first, second) == ("claimed", "processing")
    assert jobs.get_ingestion_job(factory, document_id).retry_count == 1


def test_retry_without_provider_is_plain_503(client, monkeypatch):
    test_client, _fake, factory = client
    document_id, _version = _staged_failed_job(factory)
    app.dependency_overrides[get_embedding_provider] = lambda: None
    response = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert response.status_code == 503
    assert jobs.get_ingestion_job(factory, document_id).status == "failed"


# --------------------------------------------------------------------------
# Pacer: shared across workers, bound proven with a fake clock
# --------------------------------------------------------------------------


def test_shared_pacer_is_one_process_wide_instance():
    reset_shared_pacer()
    try:
        assert shared_pacer() is shared_pacer()
    finally:
        reset_shared_pacer()


def test_pacer_bound_holds_across_concurrent_workers():
    now = [0.0]
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    pacer = QuotaPacer(
        max_items_per_window=100,
        window_seconds=60.0,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
    )
    threads = [threading.Thread(target=pacer.acquire, args=(60,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    # 60 + 60 cannot fit one 100-item window: exactly one worker waited
    # out the window, whichever thread won the lock.
    assert sleeps == [60.0]
    assert now[0] == 60.0


# --------------------------------------------------------------------------
# Backoff for transient failures
# --------------------------------------------------------------------------


def _unlimited() -> QuotaPacer:
    return QuotaPacer(max_items_per_window=10**9, window_seconds=60.0)


def test_transient_5xx_retries_with_exponential_backoff():
    sleeps: list[float] = []
    calls = [0]

    def flaky(texts):
        calls[0] += 1
        if calls[0] < 3:
            raise EmbeddingError("provider hiccup", status_code=503)
        return [[1.0] * 8 for _ in texts]

    vectors = jobs.embed_with_retry(
        flaky, ["a"], _unlimited(), sleep_fn=sleeps.append
    )
    assert len(vectors) == 1
    assert calls[0] == 3
    assert sleeps == [1.0, 2.0]


def test_backoff_exhaustion_and_non_transient_failure():
    sleeps: list[float] = []

    def always_503(texts):
        raise EmbeddingError("still down", status_code=503)

    with pytest.raises(EmbeddingError, match="still down"):
        jobs.embed_with_retry(
            always_503, ["a"], _unlimited(), max_retries=3, sleep_fn=sleeps.append
        )
    assert sleeps == [1.0, 2.0, 4.0]

    def bad_request(texts):
        raise EmbeddingError("bad request", status_code=400)

    sleeps.clear()
    with pytest.raises(EmbeddingError, match="bad request"):
        jobs.embed_with_retry(bad_request, ["a"], _unlimited(), sleep_fn=sleeps.append)
    assert sleeps == []  # rejections are never retried


# --------------------------------------------------------------------------
# Idempotent slice writes + model-change safety
# --------------------------------------------------------------------------


def test_stage_and_embedding_slice_writes_are_idempotent(client):
    _test_client, _fake, factory = client
    document_id, version = _staged_failed_job(factory)
    parsed = PdfLoader().load_bytes(BIG_PDF, filename="big.pdf")
    document = Document(
        document_id=document_id,
        title=parsed.title,
        source_type="pdf",
        source_uri=parsed.source_uri,
        created_at=datetime.now(UTC),
        metadata={"filename": "big.pdf"},
        versions=(version,),
    )
    store.stage_document_chunks(factory, document, version)  # replay
    assert store.staged_chunk_count(factory, version.version_id) == 250

    pending = store.pending_embedding_slice(factory, version.version_id)
    items = [(cid, rep, [1.0] * 8) for cid, _text, rep in pending]
    assert store.persist_embedding_slice(factory, items, model_name="m1") == 100
    assert store.persist_embedding_slice(factory, items, model_name="m1") == 0
    assert store.embedded_chunk_count(factory, version.version_id) == 100
    pending = store.pending_embedding_slice(factory, version.version_id, limit=250)
    assert len(pending) == 150


def test_resume_under_new_model_reembeds_instead_of_mixing(client):
    _test_client, _fake, factory = client
    document_id, version = _staged_failed_job(factory)
    pending = store.pending_embedding_slice(factory, version.version_id)
    store.persist_embedding_slice(
        factory,
        [(cid, rep, [1.0] * 8) for cid, _t, rep in pending],
        model_provider="fake-provider",
        model_name="old-model",
    )
    jobs.update_ingestion_job(factory, document_id, status="processing", error=None)
    healthy = ConstantEmbeddingProvider()
    jobs.run_ingestion_job(
        factory,
        healthy,
        document_id=document_id,
        version_id=version.version_id,
        model_provider="fake-provider",
        model_name="fake-constant-v1",
        pacer=_unlimited(),
    )
    # Old-model vectors discarded; everything embedded under the new one.
    assert healthy.batch_sizes == [100, 100, 50]
    session = factory()
    try:
        names = {row.model_name for row in session.query(ChunkEmbeddingRow).all()}
    finally:
        session.close()
    assert names == {"fake-constant-v1"}
    assert jobs.get_ingestion_job(factory, document_id).status == "succeeded"


# --------------------------------------------------------------------------
# Additive migration for the deployed table
# --------------------------------------------------------------------------


def test_additive_migration_preserves_existing_job_rows(tmp_path):
    db_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        "CREATE TABLE ingestion_jobs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, document_id VARCHAR(128) UNIQUE, "
        "version_id VARCHAR(128), filename VARCHAR(500), status VARCHAR(50), "
        "chunks_done INTEGER, chunks_total INTEGER, error TEXT, "
        "created_at DATETIME, updated_at DATETIME)"
    )
    connection.execute(
        "INSERT INTO ingestion_jobs (document_id, version_id, filename, status,"
        " chunks_done, chunks_total) VALUES ('doc-1', 'doc-1:v1', 'a.pdf',"
        " 'failed', 10, 250)"
    )
    connection.commit()
    connection.close()

    factory, _engine = create_session_factory(f"sqlite:///{db_path}")
    job = jobs.get_ingestion_job(factory, "doc-1")
    assert job is not None
    assert job.status == "failed"
    assert job.chunks_done == 10
    assert job.retry_count == 0
    assert job.last_retry_at is None
    # Idempotent: a second startup migrates nothing and keeps the row.
    factory2, _engine2 = create_session_factory(f"sqlite:///{db_path}")
    session = factory2()
    try:
        assert session.query(IngestionJobRow).count() == 1
    finally:
        session.close()


# --------------------------------------------------------------------------
# UI: Retry button wired to the endpoint (structural)
# --------------------------------------------------------------------------


def test_ui_offers_retry_for_retryable_failed_documents():
    static = Path(app_module.__file__).parent / "static"
    js = (static / "app.js").read_text()
    html = (static / "index.html").read_text()
    assert "/ingestion/retry" in js
    assert "doc.retryable" in js
    assert "doc-retry-button" in js
    assert "continue where it stopped" in js
    assert "use Retry beside the document" in html
    assert "innerHTML" not in js


# --------------------------------------------------------------------------
# Adversarial-review regressions (B1-B5)
# --------------------------------------------------------------------------


def test_claim_reupload_atomic_and_stale_token_cannot_overwrite(client):
    _test_client, _fake, factory = client
    document_id, _version = _staged_failed_job(factory)
    claimed, first = jobs.claim_reupload(factory, document_id)
    _again, second = jobs.claim_reupload(factory, document_id)
    assert (first, second) == ("claimed", "processing")
    # A stale worker holding a previous attempt's token cannot write.
    changed = jobs.update_ingestion_job(
        factory,
        document_id,
        only_if_status="processing",
        attempt_token="stale-token",
        status="failed",
        error="stale",
    )
    assert changed is False
    job = jobs.get_ingestion_job(factory, document_id)
    assert job.status == "processing"
    assert job.attempt_token == claimed.attempt_token


def test_pacer_rolling_window_boundary_and_rate_limit_books():
    now = [0.0]
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    pacer = QuotaPacer(
        max_items_per_window=100,
        window_seconds=60.0,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
    )
    pacer.acquire(1)
    now[0] = 59.0
    pacer.acquire(99)
    # Fixed-window would let 100 more through at t=60 (199 in ~1s);
    # rolling window waits for the t=59 booking to age out.
    pacer.acquire(100)
    assert sleeps == [1.0, 59.0]  # waits for both bookings to age out
    assert now[0] == 119.0

    # One worker's 429 does not erase other bookings, and an absurd
    # Retry-After is capped at one window.
    pacer2 = QuotaPacer(
        max_items_per_window=100,
        window_seconds=60.0,
        sleep_fn=fake_sleep,
        clock_fn=lambda: now[0],
    )
    sleeps.clear()
    now[0] = 0.0
    pacer2.acquire(50)
    pacer2.note_rate_limit(10_000.0)
    assert sleeps == [60.0]  # capped
    now[0] = 61.0
    pacer2.acquire(50)  # first booking aged out during the wait
    pacer2.acquire(50)
    assert sleeps == [60.0]  # 50+50 fits; books were not double-counted


def test_succeeded_with_missing_embeddings_is_failed_and_retryable(
    client, monkeypatch
):
    test_client, _fake, factory = client
    document_id, _version = _staged_failed_job(factory)
    jobs.update_ingestion_job(
        factory, document_id, status="succeeded", chunks_done=250, error=None
    )
    listed = test_client.get("/api/v1/documents").json()
    assert listed[0]["status"] == "failed"  # never masquerades as stored
    assert listed[0]["retryable"] is True
    answer = test_client.post(
        "/api/v1/query",
        json={
            "question": "What does async ingestion evidence line 42 say?",
            "document_ids": [document_id],
        },
    ).json()
    assert answer["citations"] == []
    assert answer["evidence"] == []

    healthy = ConstantEmbeddingProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: healthy
    captured = _capture_schedule(monkeypatch)
    retry = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert retry.status_code == 202
    captured[0]["fn"](*captured[0]["args"], **captured[0]["kwargs"])
    assert healthy.batch_sizes == [100, 100, 50]
    assert jobs.get_ingestion_job(factory, document_id).status == "succeeded"
    assert test_client.get("/api/v1/documents").json()[0]["status"] == "stored"


def test_stale_processing_job_reaped_at_runtime(client):
    test_client, _fake, factory = client
    document_id, _version = _staged_failed_job(factory)
    jobs.update_ingestion_job(
        factory,
        document_id,
        status="processing",
        error=None,
        updated_at=datetime(2020, 1, 1),
    )
    status = test_client.get(f"/api/v1/documents/{document_id}/ingestion").json()
    assert status["status"] == "failed"
    assert status["error"].startswith(jobs.INTERRUPTED_ERROR_PREFIX)
    assert status["retryable"] is True


def test_staged_more_than_total_not_retryable_but_reupload_prunes(
    client, monkeypatch
):
    test_client, _fake, factory = client
    document_id, version = _staged_failed_job(factory)
    # Orphan row from an earlier chunking: staged 251 > total 250.
    session = factory()
    try:
        from groundtruth.evidence.db import ChunkRow

        session.add(
            ChunkRow(
                id=f"{version.version_id}:chunk:9999",
                document_version_id=version.version_id,
                ordinal=9999,
                text="orphan",
                canonical_embedding_text="orphan",
                content_hash="0" * 64,
            )
        )
        session.commit()
    finally:
        session.close()
    status = test_client.get(f"/api/v1/documents/{document_id}/ingestion").json()
    assert status["retryable"] is False
    retry = test_client.post(f"/api/v1/documents/{document_id}/ingestion/retry")
    assert retry.status_code == 409
    assert jobs.get_ingestion_job(factory, document_id).retry_count == 0

    # Re-upload stages the true chunk set, pruning the orphan, and
    # the resume completes.
    healthy = ConstantEmbeddingProvider()
    app.dependency_overrides[get_embedding_provider] = lambda: healthy
    captured = _capture_schedule(monkeypatch)
    response = upload(test_client, BIG_PDF, filename="big.pdf")
    assert response.status_code == 202
    captured[0]["fn"](*captured[0]["args"], **captured[0]["kwargs"])
    assert jobs.get_ingestion_job(factory, document_id).status == "succeeded"
    assert store.staged_chunk_count(factory, version.version_id) == 250
    assert _row_counts(factory)["embeddings"] == 250


def test_small_upload_books_shared_pacer(client, monkeypatch):
    test_client, _fake, _factory = client
    bookings: list[int] = []

    class RecordingPacer(QuotaPacer):
        def acquire(self, n):
            bookings.append(n)

    monkeypatch.setattr(
        jobs, "shared_pacer", lambda: RecordingPacer(max_items_per_window=10**9)
    )
    from test_gt1_persistence import TWO_PAGE_PDF

    response = upload(test_client, TWO_PAGE_PDF)
    assert response.status_code == 200
    assert bookings == [response.json()["chunks"]]
