"""Background ingestion jobs (GT-11).

Large documents (> one slice) cannot be embedded synchronously: the
free-tier quota allows ~100 embedded items per minute, so a multi-slice
document needs minutes of paced calls — longer than a request may stay
open on Render's free edge. The upload endpoint therefore records a job
row, returns 202, and runs this module's worker as a FastAPI background
task in the same process (no new service; free tier only).

Job lifecycle: ``processing`` → ``succeeded`` | ``failed``. A job row is
created synchronously by the endpoint, so the documents list and
retrieval can exclude the document from the moment the 202 is returned.
On terminal failure the worker marks the job failed and keeps the
staged chunks + completed slices for a resumable retry (#82); the
job row itself is kept, so a later re-upload of the same content can
reset it instead of colliding on the unique ``document_id``.

A ``processing`` job left behind by a dead process (issue #53: instance
spin-down or restart mid-job) can never complete — the worker is
in-process — so application startup recovers it (see
``recover_stale_processing_jobs``): the job is marked failed with an
honest interrupted error. Since issue #82 the staged chunk rows and
completed embedding slices are KEPT (the document stays excluded from
retrieval while its job has not succeeded), so Retry — or a re-upload —
resumes embedding only the missing slices instead of re-paying for
the whole document. A partial document can never masquerade as
stored: success requires every staged chunk to have an embedding.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError

from groundtruth.domain.models import Document, DocumentVersion
from groundtruth.evidence import store
from groundtruth.evidence.db import IngestionJobRow
from groundtruth.evidence.embeddings import EmbeddingError
from groundtruth.evidence.pacing import QuotaPacer, shared_pacer

logger = logging.getLogger(__name__)

MAX_EMBED_RETRIES = 5
MAX_ERROR_CHARS = 1000
# User-triggered retry guardrails (#82): the public demo has no login,
# so Retry is atomic (one worker), capped, and cooled down.
MAX_JOB_RETRIES = store.MAX_INGESTION_RETRIES
RETRY_COOLDOWN_SECONDS = 60.0
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
# A processing job with no progress write for this long has no live
# worker (progress is written per slice; pacer waits and backoff are
# far shorter). Runtime requests reap such jobs so a failed startup
# recovery cannot strand a job in processing forever (#82).
STALE_PROCESSING_SECONDS = 900.0

# Stable prefix of the error text recovery writes on an interrupted job.
# The UI keys its "ingestion interrupted — retry" message off this
# prefix.
INTERRUPTED_ERROR_PREFIX = "Ingestion was interrupted"


@dataclass(frozen=True)
class IngestionJob:
    """Detached snapshot of an ingestion job row (safe to use after the
    session that loaded it is closed)."""

    document_id: str
    version_id: str
    filename: str | None
    status: str  # processing | succeeded | failed
    chunks_done: int
    chunks_total: int
    error: str | None
    created_at: datetime | None
    updated_at: datetime | None
    retry_count: int = 0
    last_retry_at: datetime | None = None
    workspace_id: str = "public-demo"
    attempt_token: str | None = None


def _to_job(row: IngestionJobRow) -> IngestionJob:
    return IngestionJob(
        document_id=row.document_id,
        version_id=row.version_id,
        filename=row.filename,
        status=row.status,
        chunks_done=row.chunks_done,
        chunks_total=row.chunks_total,
        error=row.error,
        created_at=row.created_at,
        updated_at=row.updated_at,
        retry_count=getattr(row, "retry_count", 0) or 0,
        last_retry_at=getattr(row, "last_retry_at", None),
        workspace_id=getattr(row, "workspace_id", "") or "",
        attempt_token=getattr(row, "attempt_token", None),
    )


def plain_job_error(
    status: str, error: str | None, *, retryable: bool = True
) -> str | None:
    """Plain-words job error safe to show anyone (#80): raw worker
    error text can carry provider/SQL internals, so only the
    interrupted state is distinguished, everything else is generic.
    Retry is only promised when the job can actually resume (#82)."""
    if status != "failed":
        return None
    remedy = (
        "use Retry to continue where it stopped, "
        "or upload the document again to retry."
        if retryable
        else "upload the document again to retry."
    )
    if error and error.startswith(INTERRUPTED_ERROR_PREFIX):
        return (
            f"{INTERRUPTED_ERROR_PREFIX} (the service restarted before "
            f"the job finished); {remedy}"
        )
    return f"Processing failed; {remedy}"


def create_ingestion_job(
    session_factory,
    *,
    document_id: str,
    version_id: str,
    filename: str | None,
    chunks_total: int,
    workspace_id: str = "public-demo",
) -> tuple[IngestionJob, bool]:
    """Insert a ``processing`` job row, or return the existing row if a
    concurrent upload of the same content already created one (the
    ``document_id`` unique constraint makes the race safe to absorb).

    Returns ``(job, created)``: ``created`` is False when an existing
    row was returned, so the caller must not schedule a second worker
    for a job another upload already owns (#80)."""
    session = session_factory()
    try:
        row = IngestionJobRow(
            document_id=document_id,
            workspace_id=workspace_id,
            version_id=version_id,
            filename=filename,
            status="processing",
            chunks_done=0,
            chunks_total=chunks_total,
            error=None,
            attempt_token=uuid.uuid4().hex,
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = (
                session.query(IngestionJobRow)
                .filter_by(document_id=document_id)
                .one_or_none()
            )
            if existing is None:
                raise
            return _to_job(existing), False
        return _to_job(row), True
    finally:
        session.close()


def get_ingestion_job(session_factory, document_id: str) -> IngestionJob | None:
    """Return the job snapshot for ``document_id``, or ``None``."""
    session = session_factory()
    try:
        row = (
            session.query(IngestionJobRow)
            .filter_by(document_id=document_id)
            .one_or_none()
        )
        return _to_job(row) if row is not None else None
    finally:
        session.close()


def update_ingestion_job(
    session_factory,
    document_id: str,
    *,
    only_if_status: str | None = None,
    attempt_token: str | None = None,
    **fields,
) -> bool:
    """Apply field updates to a job row; returns whether a row changed.

    ``only_if_status`` / ``attempt_token`` make the write conditional
    in one UPDATE (#82): a stale worker from a previous attempt, or a
    handler racing a newer claim, cannot overwrite current state.
    """
    session = session_factory()
    try:
        query = session.query(IngestionJobRow).filter_by(document_id=document_id)
        if only_if_status is not None:
            query = query.filter(IngestionJobRow.status == only_if_status)
        if attempt_token is not None:
            query = query.filter(IngestionJobRow.attempt_token == attempt_token)
        fields.setdefault("updated_at", datetime.now(UTC).replace(tzinfo=None))
        changed = query.update(fields, synchronize_session=False)
        session.commit()
        return bool(changed)
    finally:
        session.close()


def claim_reupload(
    session_factory,
    document_id: str,
    *,
    workspace_id: str | None = None,
    filename: str | None = None,
    chunks_total: int | None = None,
    chunks_done: int = 0,
) -> tuple[IngestionJob | None, str]:
    """Atomically claim a non-processing job for a re-upload worker.

    One conditional UPDATE (status is not ``processing``) decides the
    single owner (#82): concurrent re-uploads, or a re-upload racing
    Retry, produce exactly one worker — the loser observes
    ``processing`` and must not schedule another. The claim mints a
    fresh attempt token and resets the user-retry cap/cooldown (the
    file was supplied again). Returns ``(job, outcome)`` with outcome
    ``claimed`` | ``processing`` | ``not_found``.
    """
    token = uuid.uuid4().hex
    fields: dict = {
        IngestionJobRow.status: "processing",
        IngestionJobRow.chunks_done: chunks_done,
        IngestionJobRow.error: None,
        IngestionJobRow.retry_count: 0,
        IngestionJobRow.last_retry_at: None,
        IngestionJobRow.attempt_token: token,
        IngestionJobRow.updated_at: datetime.now(UTC).replace(tzinfo=None),
    }
    if filename is not None:
        fields[IngestionJobRow.filename] = filename
    if chunks_total is not None:
        fields[IngestionJobRow.chunks_total] = chunks_total
    session = session_factory()
    try:
        claim_query = session.query(IngestionJobRow).filter(
            IngestionJobRow.document_id == document_id,
            IngestionJobRow.status != "processing",
        )
        if workspace_id is not None:
            claim_query = claim_query.filter(
                IngestionJobRow.workspace_id == workspace_id
            )
        claimed = claim_query.update(fields, synchronize_session=False)
        session.commit()
    finally:
        session.close()
    job = get_ingestion_job(session_factory, document_id)
    if claimed:
        return job, "claimed"
    if job is None:
        return None, "not_found"
    return job, "processing"


def reset_ingestion_job(
    session_factory,
    document_id: str,
    *,
    filename: str | None = None,
    chunks_total: int | None = None,
    chunks_done: int = 0,
) -> tuple[IngestionJob | None, str]:
    """Back-compat name for :func:`claim_reupload` (atomic since #82)."""
    return claim_reupload(
        session_factory,
        document_id,
        filename=filename,
        chunks_total=chunks_total,
        chunks_done=chunks_done,
    )


def recover_stale_processing_jobs(session_factory, *, stale_before=None) -> int:
    """Recover ``processing`` jobs left behind by a dead process (#53).

    The worker is in-process, so a ``processing`` job cannot survive a
    restart by definition: any such row found at startup belongs to a
    worker that will never report again. Each is marked ``failed``
    with an honest interruption error — never stuck ``processing``
    forever. Since #82 staged chunks and completed embedding slices
    are kept (retrieval excludes the document until its job succeeds),
    so Retry or a re-upload resumes only the missing slices.
    ``chunks_done`` is reconciled to the real embedded count.
    Succeeded and failed jobs are untouched. Returns how many jobs
    recovered. Idempotent: a second run finds nothing to do.
    ``stale_before`` limits recovery to jobs with no progress write
    since that moment — the runtime reaper path (#82), used when
    startup recovery itself failed or a worker died without a
    restart. One job's failure never aborts recovery of the rest.
    """
    session = session_factory()
    try:
        query = session.query(IngestionJobRow).filter(
            IngestionJobRow.status == "processing"
        )
        if stale_before is not None:
            query = query.filter(IngestionJobRow.updated_at <= stale_before)
        stale = [(row.document_id, row.version_id) for row in query.all()]
    finally:
        session.close()
    recovered = 0
    for document_id, version_id in stale:
        try:
            done = store.embedded_chunk_count(session_factory, version_id)
        except Exception:
            logger.exception(
                "Failed to count embedded chunks for interrupted job %s",
                document_id,
            )
            done = None
        fields: dict = {
            "status": "failed",
            "error": (
                f"{INTERRUPTED_ERROR_PREFIX} (the service restarted before "
                "the job finished); use Retry to continue where it stopped, "
                "or upload the document again to retry."
            ),
        }
        if done is not None:
            fields["chunks_done"] = done
        try:
            # Conditional: a worker that reported in the meantime
            # (status no longer processing) is never overwritten.
            if update_ingestion_job(
                session_factory,
                document_id,
                only_if_status="processing",
                **fields,
            ):
                recovered += 1
        except Exception:
            logger.exception(
                "Failed to recover stale ingestion job %s", document_id
            )
    return recovered


def reap_stale_processing_jobs(session_factory) -> int:
    """Runtime reaper (#82): recover processing jobs with no progress
    write for STALE_PROCESSING_SECONDS. Cheap enough to call from
    status/list/retry requests; never raises into the request."""
    try:
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=STALE_PROCESSING_SECONDS
        )
        return recover_stale_processing_jobs(session_factory, stale_before=cutoff)
    except Exception:
        logger.exception("Stale ingestion-job reaper failed")
        return 0


def claim_retry(
    session_factory,
    document_id: str,
    *,
    workspace_id: str | None = None,
    cooldown_seconds: float = RETRY_COOLDOWN_SECONDS,
    max_retries: int = MAX_JOB_RETRIES,
    now: datetime | None = None,
) -> tuple[IngestionJob | None, str]:
    """Atomically claim a failed job for one retry worker (#82).

    Returns ``(job, outcome)``. Outcome ``claimed`` means the caller
    owns the single worker and must schedule it; the conditional
    UPDATE (status still ``failed``, cap not exhausted, cooldown
    elapsed) makes concurrent Retry clicks safe — exactly one wins,
    the rest observe ``processing``. Other outcomes: ``not_found``,
    ``processing``, ``succeeded``, ``cooldown``, ``exhausted``.
    The cap + cooldown bound the unauthenticated retry endpoint's
    embedding-quota surface on the public demo.
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    session = session_factory()
    try:
        claim_query = session.query(IngestionJobRow).filter(
            IngestionJobRow.document_id == document_id,
            IngestionJobRow.status.notin_(["processing", "succeeded"]),
            IngestionJobRow.retry_count < max_retries,
            (IngestionJobRow.last_retry_at.is_(None))
            | (
                IngestionJobRow.last_retry_at
                <= moment - timedelta(seconds=cooldown_seconds)
            ),
        )
        if workspace_id is not None:
            claim_query = claim_query.filter(
                IngestionJobRow.workspace_id == workspace_id
            )
        claimed = claim_query.update(
            {
                IngestionJobRow.status: "processing",
                IngestionJobRow.error: None,
                IngestionJobRow.retry_count: IngestionJobRow.retry_count + 1,
                IngestionJobRow.last_retry_at: moment,
                IngestionJobRow.attempt_token: uuid.uuid4().hex,
                IngestionJobRow.updated_at: moment,
            },
            synchronize_session=False,
        )
        session.commit()
    finally:
        session.close()
    job = get_ingestion_job(session_factory, document_id)
    if claimed:
        return job, "claimed"
    if job is None:
        return None, "not_found"
    if job.status == "processing":
        return job, "processing"
    if job.status == "succeeded":
        return job, "succeeded"
    if job.retry_count >= max_retries:
        return job, "exhausted"
    return job, "cooldown"


def _is_transient(exc: EmbeddingError) -> bool:
    """429 (quota), 5xx (provider hiccup) and transport errors (no
    status) are worth retrying; other 4xx rejections cannot succeed
    on a replay and fail immediately."""
    if exc.transient is not None:
        return exc.transient
    return (
        exc.status_code is None
        or exc.status_code == 429
        or exc.status_code >= 500
    )


def embed_with_retry(
    embed_fn: Callable[[list[str]], Sequence[Sequence[float]]],
    texts: list[str],
    pacer: QuotaPacer,
    max_retries: int = MAX_EMBED_RETRIES,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    backoff_base: float = BACKOFF_BASE_SECONDS,
    backoff_cap: float = BACKOFF_CAP_SECONDS,
) -> Sequence[Sequence[float]]:
    """Embed one slice with quota pacing and bounded transient retries.

    Every attempt books quota through the (shared) pacer first, so a
    retried slice cannot push the worker over 100 embeds/60s. 429s
    wait out the provider's ``Retry-After`` / quota window via the
    pacer; 5xx and transport failures back off exponentially
    (1s, 2s, 4s, … capped). After ``max_retries`` retries the last
    error propagates and the job lands in explicit ``failed``.
    """
    attempts = 0
    while True:
        pacer.acquire(len(texts))
        try:
            return embed_fn(texts)
        except EmbeddingError as exc:
            if not _is_transient(exc) or attempts >= max_retries:
                raise
            attempts += 1
            if exc.status_code == 429:
                pacer.note_rate_limit(exc.retry_after)
            else:
                sleep_fn(min(backoff_cap, backoff_base * (2 ** (attempts - 1))))


def run_ingestion_job(
    session_factory,
    embedding_provider,
    document: Document | None = None,
    version: DocumentVersion | None = None,
    *,
    document_id: str | None = None,
    version_id: str | None = None,
    model_provider: str = "",
    model_name: str = "",
    pacer: QuotaPacer | None = None,
    max_retries: int = MAX_EMBED_RETRIES,
    attempt_token: str | None = None,
) -> None:
    """Background worker for one large document; resumable (#82).

    With ``document``/``version`` (fresh upload or re-upload) all
    chunk rows are staged in Postgres first; without them (Retry
    after a restart) the staged rows are the source of truth. Either
    way the worker embeds only chunks with no embedding row yet, one
    paced slice at a time, writing each slice idempotently and
    updating progress after it. Success requires every staged chunk
    embedded — a partial document is never marked succeeded. On
    failure the job is marked ``failed`` with plain words and staged
    rows are kept for Retry; the document stays out of retrieval
    until the job succeeds. Progress-update failures are logged and
    swallowed — they must never mask the outcome they report.
    """
    doc_id = document_id or (document.document_id if document else None)
    ver_id = version_id or (version.version_id if version else None)
    if doc_id is None or ver_id is None:
        raise ValueError("run_ingestion_job needs a document/version or their ids")
    quota = pacer if pacer is not None else shared_pacer()
    try:
        if document is not None and version is not None:
            store.stage_document_chunks(session_factory, document, version)
            total = len(version.chunks)
        else:
            total = store.staged_chunk_count(session_factory, ver_id)
        job = get_ingestion_job(session_factory, doc_id)
        expected = job.chunks_total if job is not None else total
        if total != expected or total == 0:
            raise RuntimeError(
                f"Staged {total} of {expected} chunks; cannot resume "
                "without the document."
            )
        store.discard_mismatched_embeddings(
            session_factory,
            ver_id,
            model_provider=model_provider,
            model_name=model_name,
        )
        while True:
            pending = store.pending_embedding_slice(session_factory, ver_id)
            if not pending:
                break
            vectors = embed_with_retry(
                embedding_provider.embed,
                [text for _chunk_id, text, _rep in pending],
                quota,
                max_retries,
            )
            if len(vectors) != len(pending):
                raise RuntimeError(
                    f"Embedding provider returned {len(vectors)} vectors "
                    f"for {len(pending)} chunks."
                )
            store.persist_embedding_slice(
                session_factory,
                [
                    (chunk_id, representation, vector)
                    for (chunk_id, _text, representation), vector in zip(
                        pending, vectors, strict=True
                    )
                ],
                model_provider=model_provider,
                model_name=model_name,
            )
            try:
                update_ingestion_job(
                    session_factory,
                    doc_id,
                    only_if_status="processing",
                    attempt_token=attempt_token,
                    chunks_done=store.embedded_chunk_count(
                        session_factory, ver_id
                    ),
                )
            except Exception:
                logger.exception(
                    "Failed to update ingestion progress for %s", doc_id
                )
        embedded = store.embedded_chunk_count(session_factory, ver_id)
        if embedded != total:
            raise RuntimeError(
                f"Ingestion incomplete: embedded {embedded} of {total} chunks."
            )
        update_ingestion_job(
            session_factory,
            doc_id,
            only_if_status="processing",
            attempt_token=attempt_token,
            status="succeeded",
            chunks_done=embedded,
            chunks_total=total,
            error=None,
        )
    except Exception as exc:
        # The job row is the durable record of this failure (the UI
        # polls it), so the worker deliberately does NOT re-raise.
        # Staged rows are kept (#82): Retry resumes the missing
        # slices, and retrieval excludes the document until success.
        logger.exception("Ingestion job failed for %s", doc_id)
        try:
            fields: dict = {
                "status": "failed",
                "error": plain_job_error("failed", str(exc)),
            }
            try:
                fields["chunks_done"] = store.embedded_chunk_count(
                    session_factory, ver_id
                )
            except Exception:
                logger.exception(
                    "Failed to count embedded chunks for %s", doc_id
                )
            update_ingestion_job(
                session_factory,
                doc_id,
                only_if_status="processing",
                attempt_token=attempt_token,
                **fields,
            )
        except Exception:
            logger.exception("Failed to mark ingestion job failed for %s", doc_id)
