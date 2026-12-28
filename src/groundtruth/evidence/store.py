"""Persistence of parsed documents into the evidence store.

Writes domain :class:`~groundtruth.domain.models.Document` /
:class:`~groundtruth.domain.models.DocumentVersion` objects into the
SQLAlchemy row models defined in :mod:`groundtruth.evidence.db`.

Idempotency: document versions are content-addressed. If a version row with
the same ``content_hash`` already exists, nothing is written and the existing
ids are returned with ``duplicate=True`` — re-uploading the same file is a
safe no-op.

Two write paths share the row builders below:

* :func:`persist_document` — one transaction for the whole document. Kept
  for store-level callers and tests that persist small documents.
* :func:`persist_document_sliced` — the API upload path (GT-10). Chunks are
  embedded and committed in slices of at most :data:`INGEST_SLICE_SIZE`, so
  the work done inside one HTTP request stays bounded no matter how large
  the document is. A failure in any slice deletes the partially stored
  document before the original error propagates, so callers never observe
  a half-ingested document.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from groundtruth.domain.models import Chunk, Document, DocumentVersion
from groundtruth.evidence.db import (
    ChunkEmbeddingRow,
    ChunkRow,
    DocumentRow,
    DocumentVersionRow,
    IngestionJobRow,
)

PUBLIC_WORKSPACE_ID = "public-demo"


def incomplete_document_ids(
    session, document_ids=None, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> set[str]:
    """Document ids whose ingestion has not completed (GT-11).

    A document is incomplete when it has a job row in ``processing`` or
    ``failed`` state. Documents with no job row are synchronous ingests,
    complete by definition; ``succeeded`` jobs are complete. Callers use
    this to exclude partial documents from retrieval (the list
    surfaces them labelled processing/failed, issue #80) —
    a half-ingested document must never be answered from or presented
    as stored/searchable.
    """
    # Anything that is not a succeeded job is incomplete — including
    # unknown/future statuses, which must never read as stored (#80).
    jobs_query = session.query(IngestionJobRow.document_id).filter(
        IngestionJobRow.status != "succeeded"
    )
    jobs_query = jobs_query.filter(
        IngestionJobRow.workspace_id.in_(sorted(workspace_ids))
    )
    if document_ids is not None:
        jobs_query = jobs_query.filter(
            IngestionJobRow.document_id.in_(sorted(document_ids))
        )
    incomplete = {row_id for (row_id,) in jobs_query.all()}
    # A succeeded/no-job document whose embeddings are missing is
    # also incomplete (#82): staged chunks without vectors must never
    # enter retrieval via the lexical half and masquerade as stored.
    chunk_counts_query = (
        session.query(DocumentVersionRow.document_id, func.count(ChunkRow.id))
        .join(ChunkRow, ChunkRow.document_version_id == DocumentVersionRow.id)
        .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
        .group_by(DocumentVersionRow.document_id)
    )
    embedded_counts_query = (
        session.query(
            DocumentVersionRow.document_id,
            func.count(func.distinct(ChunkEmbeddingRow.chunk_id)),
        )
        .join(ChunkRow, ChunkRow.document_version_id == DocumentVersionRow.id)
        .join(ChunkEmbeddingRow, ChunkEmbeddingRow.chunk_id == ChunkRow.id)
        .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
        .group_by(DocumentVersionRow.document_id)
    )
    ws_filter = DocumentRow.workspace_id.in_(sorted(workspace_ids))
    chunk_counts_query = chunk_counts_query.filter(ws_filter)
    embedded_counts_query = embedded_counts_query.filter(ws_filter)
    if document_ids is not None:
        scoped = DocumentVersionRow.document_id.in_(sorted(document_ids))
        chunk_counts_query = chunk_counts_query.filter(scoped)
        embedded_counts_query = embedded_counts_query.filter(scoped)
    chunk_counts = dict(chunk_counts_query.all())
    embedded_counts = dict(embedded_counts_query.all())
    for document_id, chunks in chunk_counts.items():
        if chunks > 0 and embedded_counts.get(document_id, 0) < chunks:
            incomplete.add(document_id)
    return incomplete

logger = logging.getLogger(__name__)

# Maximum number of chunks embedded + committed per slice by
# persist_document_sliced. Bounds the peak memory and the size of any
# single SQL statement (100 embedding rows of 3072 dimensions is ~4 MB of
# parameters) inside one upload request, independent of document size.
INGEST_SLICE_SIZE = 100


@dataclass(frozen=True)
class StoredDocument:
    document_id: str
    version_id: str
    chunk_count: int
    duplicate: bool


@dataclass(frozen=True)
class DocumentSummary:
    """One row of the documents list: enough for a UI to show what has
    been uploaded without loading chunk content.

    ``status`` is the honest ingestion state (issue #80): ``stored``
    (searchable), ``processing`` (job running, not searchable yet) or
    ``failed`` (job failed/interrupted, not searchable; re-upload to
    retry). ``reason`` is a plain-words explanation for non-stored
    rows — never raw internal error text.
    """

    document_id: str
    title: str
    filename: str | None
    pages: int | None
    chunk_count: int
    created_at: datetime | None
    status: str = "stored"
    reason: str | None = None
    pages_with_text: int | None = None
    chunks_total: int | None = None
    # Issue #82: a failed job whose staged chunks are all in Postgres
    # can be resumed with Retry (no re-upload). False for legacy or
    # partially staged failures, where re-upload is the honest path.
    retryable: bool = False
    chunks_done: int | None = None
    # Issue #94: owning workspace ("public-demo" or a private id).
    workspace_id: str = PUBLIC_WORKSPACE_ID


# Plain-words list reasons for non-stored documents. Raw job error text
# can carry provider/parser internals, so the list never echoes it;
# the ingestion endpoint keeps the detailed error for the uploader's
# own polling session.
_PROCESSING_REASON = "Still being processed — not searchable yet."
_FAILED_REASON = "Processing failed — upload the document again to retry."
_INTERRUPTED_REASON = "Ingestion was interrupted — upload the document again to retry."
_FAILED_RETRYABLE_REASON = (
    "Processing failed — use Retry to continue where it stopped, "
    "or upload the document again to retry."
)
_INTERRUPTED_RETRYABLE_REASON = (
    "Ingestion was interrupted — use Retry to continue where it "
    "stopped, or upload the document again to retry."
)

# Cap on user-triggered retries per job (issue #82): the public demo
# has no login, so the retry endpoint must not be an unbounded
# embedding-quota trigger. Re-uploading the file remains possible.
MAX_INGESTION_RETRIES = 5


def _job_reason(status: str, error: str | None, *, retryable: bool = False) -> str:
    if status == "processing":
        return _PROCESSING_REASON
    interrupted = bool(error and error.startswith("Ingestion was interrupted"))
    if retryable:
        return _INTERRUPTED_RETRYABLE_REASON if interrupted else _FAILED_RETRYABLE_REASON
    return _INTERRUPTED_REASON if interrupted else _FAILED_REASON


def _is_retryable(job, staged_chunks: int) -> bool:
    """A failed job can resume without re-upload only when every chunk
    is staged in Postgres (#82) and the retry cap is not exhausted."""
    # Exact equality: staged > total means orphan rows the worker
    # would refuse; offering Retry then would burn attempts on a
    # guaranteed failure (#82 adversarial review B5).
    return (
        job is not None
        and job.status != "processing"
        and job.chunks_total > 0
        and staged_chunks == job.chunks_total
        and (getattr(job, "retry_count", 0) or 0) < MAX_INGESTION_RETRIES
    )


def _meta_str(metadata: dict, key: str) -> str | None:
    value = metadata.get(key)
    return value if isinstance(value, str) else None


def _meta_int(metadata: dict, key: str) -> int | None:
    value = metadata.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _filename_title(filename: str | None) -> str:
    """Display title from an upload filename: basename stem only, so
    path-shaped names never reach list/scope surfaces (#80)."""
    from pathlib import Path

    stem = Path(filename or "").stem
    return " ".join(stem.split()) or "Untitled document"


def list_documents(
    session_factory, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> list[DocumentSummary]:
    """Every known document, newest first, with its ingestion state.

    Stored documents carry their total chunk count across versions;
    ``filename``/``pages``/``pages_with_text`` come from the upload
    metadata recorded at ingest time (older or programmatic writes
    report them as ``None``). Documents whose ingestion is processing
    or failed are listed too, labelled as such (issue #80: hiding
    them was a silent failure) — including job-only rows whose
    document rows were never created or were cleaned up after a
    failure. Callers that need only searchable documents must filter
    on ``status == "stored"``; retrieval excludes incomplete
    documents structurally regardless of this list.
    """
    session = session_factory()
    try:
        chunk_counts = dict(
            session.query(DocumentVersionRow.document_id, func.count(ChunkRow.id))
            .join(ChunkRow, ChunkRow.document_version_id == DocumentVersionRow.id)
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .filter(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            .group_by(DocumentVersionRow.document_id)
            .all()
        )
        # Column-limited (issue #88): the list needs job state, not
        # every bookkeeping column of every job row.
        jobs = {
            row.document_id: row
            for row in session.query(
                IngestionJobRow.document_id,
                IngestionJobRow.version_id,
                IngestionJobRow.filename,
                IngestionJobRow.status,
                IngestionJobRow.chunks_done,
                IngestionJobRow.chunks_total,
                IngestionJobRow.error,
                IngestionJobRow.retry_count,
                IngestionJobRow.created_at,
                IngestionJobRow.workspace_id,
            )
            .filter(IngestionJobRow.workspace_id.in_(sorted(workspace_ids)))
            .all()
        }
        staged_by_version = dict(
            session.query(ChunkRow.document_version_id, func.count(ChunkRow.id))
            .join(
                DocumentVersionRow,
                DocumentVersionRow.id == ChunkRow.document_version_id,
            )
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .filter(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            .group_by(ChunkRow.document_version_id)
            .all()
        )
        embedded_by_document = dict(
            session.query(
                DocumentVersionRow.document_id,
                func.count(func.distinct(ChunkEmbeddingRow.chunk_id)),
            )
            .join(ChunkRow, ChunkRow.document_version_id == DocumentVersionRow.id)
            .join(ChunkEmbeddingRow, ChunkEmbeddingRow.chunk_id == ChunkRow.id)
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .filter(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            .group_by(DocumentVersionRow.document_id)
            .all()
        )
        summaries: list[DocumentSummary] = []
        seen: set[str] = set()
        rows = (
            session.query(
                DocumentRow.id,
                DocumentRow.title,
                DocumentRow.metadata_json,
                DocumentRow.created_at,
                DocumentRow.workspace_id,
            )
            .filter(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            .order_by(DocumentRow.created_at.desc(), DocumentRow.id)
            .all()
        )
        for row in rows:
            seen.add(row.id)
            metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
            job = jobs.get(row.id)
            actual_chunks = chunk_counts.get(row.id, 0)
            if job is None or job.status == "succeeded":
                # "Stored" must mean searchable: a document row with
                # no chunks is a failed state, not a stored one (#80).
                if actual_chunks == 0:
                    summaries.append(
                        DocumentSummary(
                            document_id=row.id,
                            title=row.title,
                            filename=_meta_str(metadata, "filename"),
                            pages=_meta_int(metadata, "pages"),
                            chunk_count=0,
                            created_at=row.created_at,
                            status="failed",
                            reason=(
                                "No searchable passages are stored for this "
                                "document — upload it again to retry."
                            ),
                            pages_with_text=_meta_int(metadata, "pages_with_text"),
                            workspace_id=row.workspace_id,
                        )
                    )
                elif embedded_by_document.get(row.id, 0) < actual_chunks:
                    # Chunks staged but embeddings missing (#82):
                    # failed, never stored/searchable. Retryable only
                    # with a job whose staged count matches exactly.
                    retryable = bool(
                        job is not None
                        and _is_retryable(
                            job, staged_by_version.get(job.version_id, 0)
                        )
                    )
                    summaries.append(
                        DocumentSummary(
                            document_id=row.id,
                            title=row.title,
                            filename=_meta_str(metadata, "filename"),
                            pages=_meta_int(metadata, "pages"),
                            chunk_count=actual_chunks,
                            created_at=row.created_at,
                            status="failed",
                            reason=_job_reason(
                                "failed", None, retryable=retryable
                            ),
                            pages_with_text=_meta_int(metadata, "pages_with_text"),
                            chunks_total=actual_chunks,
                            retryable=retryable,
                            chunks_done=embedded_by_document.get(row.id, 0),
                            workspace_id=row.workspace_id,
                        )
                    )
                else:
                    summaries.append(
                        DocumentSummary(
                            document_id=row.id,
                            title=row.title,
                            filename=_meta_str(metadata, "filename"),
                            pages=_meta_int(metadata, "pages"),
                            chunk_count=actual_chunks,
                            created_at=row.created_at,
                            status="stored",
                            pages_with_text=_meta_int(metadata, "pages_with_text"),
                            workspace_id=row.workspace_id,
                        )
                    )
            else:
                status = "processing" if job.status == "processing" else "failed"
                retryable = _is_retryable(job, staged_by_version.get(job.version_id, 0))
                summaries.append(
                    DocumentSummary(
                        document_id=row.id,
                        title=row.title,
                        filename=_meta_str(metadata, "filename") or job.filename,
                        pages=_meta_int(metadata, "pages"),
                        # Row truth, not job bookkeeping (#80).
                        chunk_count=actual_chunks,
                        created_at=row.created_at,
                        status=status,
                        reason=_job_reason(status, job.error, retryable=retryable),
                        pages_with_text=_meta_int(metadata, "pages_with_text"),
                        chunks_total=job.chunks_total,
                        retryable=retryable,
                        chunks_done=job.chunks_done,
                        workspace_id=row.workspace_id,
                    )
                )
        for document_id, job in jobs.items():
            if document_id in seen:
                continue
            filename = job.filename
            title = _filename_title(filename)
            if job.status == "succeeded":
                # A succeeded job with no document row is a lost
                # document; surface it as failed, never vanish (#80).
                status, reason = "failed", _FAILED_REASON
            elif job.status == "processing":
                status, reason = "processing", _PROCESSING_REASON
            else:
                status, reason = "failed", _job_reason("failed", job.error)
            summaries.append(
                DocumentSummary(
                    document_id=document_id,
                    title=title,
                    filename=filename,
                    pages=None,
                    chunk_count=0,
                    created_at=job.created_at,
                    status=status,
                    reason=reason,
                    chunks_total=job.chunks_total,
                    chunks_done=job.chunks_done,
                    workspace_id=job.workspace_id,
                )
            )
        # Newest first; document_id ascending as the stable tie-break.
        summaries.sort(key=lambda s: s.document_id)
        summaries.sort(
            key=lambda s: (s.created_at is not None, s.created_at), reverse=True
        )
        return summaries
    finally:
        session.close()


def document_exists(
    session_factory, document_id: str, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> bool:
    """Whether a document row with this id exists at all (issue #65).

    Used by the query endpoint to reject an unknown scope before any
    other query path runs, so no path can silently fall back to
    library-wide search. Unlike ``list_documents``, this sees documents
    whose ingestion is still incomplete — those are known, not unknown.
    """
    session = session_factory()
    try:
        return (
            session.query(DocumentRow)
            .filter(
                DocumentRow.id == document_id,
                DocumentRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .first()
            is not None
        )
    finally:
        session.close()


def existing_document_ids(
    session_factory, document_ids, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> set[str]:
    """Which of ``document_ids`` have a document row (one query).

    The query endpoint validates a whole multi-document selection
    (issue #70) with this instead of one session per id."""
    session = session_factory()
    try:
        rows = (
            session.query(DocumentRow.id)
            .filter(
                DocumentRow.id.in_(list(document_ids)),
                DocumentRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .all()
        )
        return {row[0] for row in rows}
    finally:
        session.close()


def document_titles(
    session_factory, document_ids, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> dict[str, str]:
    """Titles by document id, including documents still processing
    (including job-only rows) — guidance under a scope needs
    to name a ticked-but-unsearchable document, not drop it."""
    session = session_factory()
    try:
        titles = dict(
            session.query(DocumentRow.id, DocumentRow.title)
            .filter(
                DocumentRow.id.in_(list(document_ids)),
                DocumentRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .all()
        )
        for document_id, filename in (
            session.query(IngestionJobRow.document_id, IngestionJobRow.filename)
            .filter(
                IngestionJobRow.document_id.in_(list(document_ids)),
                IngestionJobRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .all()
        ):
            titles.setdefault(document_id, _filename_title(filename))
        return titles
    finally:
        session.close()


def incomplete_document_titles(
    session_factory, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> list[str]:
    """Titles of documents whose ingestion has not completed, in id
    order. A library-wide answer that
    claims to cover every document (issue #71 broad sections) must
    name them as not searched yet instead of omitting them."""
    session = session_factory()
    try:
        incomplete = incomplete_document_ids(
            session, workspace_ids=workspace_ids
        )
        if not incomplete:
            return []
        titles = dict(
            session.query(DocumentRow.id, DocumentRow.title)
            .filter(
                DocumentRow.id.in_(list(incomplete)),
                DocumentRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .all()
        )
        # Job-only incomplete documents (partial rows cleaned up after
        # a failure, or a large upload whose first slice has not
        # landed) have no document row; name them from the job's
        # filename instead of omitting them silently (#80).
        for document_id, filename in (
            session.query(IngestionJobRow.document_id, IngestionJobRow.filename)
            .filter(
                IngestionJobRow.document_id.in_(list(incomplete)),
                IngestionJobRow.workspace_id.in_(sorted(workspace_ids)),
            )
            .all()
        ):
            if document_id not in titles:
                titles[document_id] = _filename_title(filename)
        return [titles[doc_id] for doc_id in sorted(titles)]
    finally:
        session.close()


def find_stored_version(
    session_factory, content_hash: str, workspace_id: str = PUBLIC_WORKSPACE_ID
) -> StoredDocument | None:
    """Return the stored version for ``content_hash`` IN ONE WORKSPACE.

    Duplicate detection is workspace-scoped (issue #94): the same
    content in another user's workspace (or the demo) is not a
    duplicate, must not be returned, and must not reveal existence."""
    session = session_factory()
    try:
        row = (
            session.query(DocumentVersionRow)
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .filter(
                DocumentVersionRow.content_hash == content_hash,
                DocumentRow.workspace_id == workspace_id,
            )
            .one_or_none()
        )
        if row is None:
            return None
        return StoredDocument(
            document_id=row.document_id,
            version_id=row.id,
            chunk_count=len(row.chunks),
            duplicate=True,
        )
    finally:
        session.close()


def _chunk_row(chunk: Chunk, version_id: str) -> ChunkRow:
    return ChunkRow(
        id=chunk.chunk_id,
        document_version_id=version_id,
        section_id=chunk.section_id,
        ordinal=chunk.ordinal,
        text=chunk.text,
        canonical_embedding_text=chunk.text,
        content_hash=chunk.content_hash,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        source_span=dict(chunk.source_span),
        structural_path=list(chunk.structural_path),
        representation_version=chunk.representation_version,
    )


def _embedding_row(
    chunk: Chunk,
    vector: Sequence[float],
    *,
    model_provider: str,
    model_name: str,
) -> ChunkEmbeddingRow:
    return ChunkEmbeddingRow(
        chunk_id=chunk.chunk_id,
        model_provider=model_provider,
        model_name=model_name,
        representation_version=chunk.representation_version,
        dimensions=len(vector),
        vector=list(vector),
    )


def _add_document_and_version(session, document: Document, version: DocumentVersion) -> None:
    """Add the document + version rows and flush, so later inserts in the
    same transaction can reference them (GT-8's FK-safe ordering)."""
    existing_doc = session.get(DocumentRow, document.document_id)
    if existing_doc is not None and existing_doc.workspace_id != document.workspace_id:
        # Id collision across workspaces must never merge rows or
        # reveal the other workspace's document (issue #94).
        raise ValueError("Document id already belongs to a different workspace.")
    if existing_doc is None:
        session.add(
            DocumentRow(
                id=document.document_id,
                workspace_id=document.workspace_id,
                title=document.title,
                source_type=document.source_type,
                source_uri=document.source_uri,
                metadata_json=dict(document.metadata),
            )
        )
    session.add(
        DocumentVersionRow(
            id=version.version_id,
            document_id=document.document_id,
            version_label=version.version_label,
            source_uri=version.source_uri,
            content_hash=version.content_hash,
            effective_from=version.effective_from,
            effective_until=version.effective_until,
        )
    )
    session.flush()


def persist_document(
    session_factory,
    document: Document,
    version: DocumentVersion,
    *,
    embeddings: Sequence[Sequence[float]] | None = None,
    model_provider: str = "",
    model_name: str = "",
) -> StoredDocument:
    """Persist ``document`` + ``version`` (+ optional chunk embeddings).

    ``embeddings``, when supplied, must contain exactly one vector per chunk
    in ``version.chunks``; they are written as :class:`ChunkEmbeddingRow`
    rows tagged with ``model_provider`` / ``model_name``.
    """
    if embeddings is not None and len(embeddings) != len(version.chunks):
        raise ValueError(
            f"Got {len(embeddings)} embeddings for {len(version.chunks)} chunks."
        )

    session = session_factory()
    try:
        existing = (
            session.query(DocumentVersionRow)
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .filter(
                DocumentVersionRow.content_hash == version.content_hash,
                DocumentRow.workspace_id == document.workspace_id,
            )
            .one_or_none()
        )
        if existing is not None:
            return StoredDocument(
                document_id=existing.document_id,
                version_id=existing.id,
                chunk_count=len(existing.chunks),
                duplicate=True,
            )

        # Insert order must be deterministic: the row classes declare FK
        # columns but ChunkEmbeddingRow has no ORM relationship to ChunkRow,
        # so the unit of work cannot infer that chunks must be inserted
        # before their embeddings. Without the explicit flushes below, a
        # single commit() may flush chunk_embeddings first, which an
        # FK-enforcing database (Postgres in production) rejects. Flush in
        # dependency order inside this transaction instead: document +
        # version, then chunks, then embeddings.
        try:
            _add_document_and_version(session, document, version)
            for chunk in version.chunks:
                session.add(_chunk_row(chunk, version.version_id))
            session.flush()
            if embeddings is not None:
                for chunk, vector in zip(version.chunks, embeddings, strict=True):
                    session.add(
                        _embedding_row(
                            chunk,
                            vector,
                            model_provider=model_provider,
                            model_name=model_name,
                        )
                    )
            session.commit()
        except IntegrityError:
            # A concurrent upload of the same content won the race; treat this
            # upload as the duplicate instead of failing it.
            session.rollback()
            winner = (
                session.query(DocumentVersionRow)
                .join(
                    DocumentRow, DocumentRow.id == DocumentVersionRow.document_id
                )
                .filter(
                    DocumentVersionRow.content_hash == version.content_hash,
                    DocumentRow.workspace_id == document.workspace_id,
                )
                .one_or_none()
            )
            if winner is None:
                raise
            return StoredDocument(
                document_id=winner.document_id,
                version_id=winner.id,
                chunk_count=len(winner.chunks),
                duplicate=True,
            )
        return StoredDocument(
            document_id=document.document_id,
            version_id=version.version_id,
            chunk_count=len(version.chunks),
            duplicate=False,
        )
    finally:
        session.close()


def _persist_slice(
    session_factory,
    document: Document,
    version: DocumentVersion,
    slice_chunks: Sequence[Chunk],
    vectors: Sequence[Sequence[float]],
    *,
    first: bool,
    model_provider: str,
    model_name: str,
) -> None:
    """Commit one slice of chunks (+ their embeddings) in its own
    transaction. The first slice also creates the document + version rows;
    later slices append to the version the first slice committed. Keeps
    GT-8's deterministic flush order (parents, chunks, embeddings) inside
    the transaction."""
    session = session_factory()
    try:
        if first:
            _add_document_and_version(session, document, version)
        for chunk in slice_chunks:
            session.add(_chunk_row(chunk, version.version_id))
        session.flush()
        for chunk, vector in zip(slice_chunks, vectors, strict=True):
            session.add(
                _embedding_row(
                    chunk,
                    vector,
                    model_provider=model_provider,
                    model_name=model_name,
                )
            )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def stage_document_chunks(
    session_factory,
    document: Document,
    version: DocumentVersion,
) -> StoredDocument:
    """Persist document + version + ALL chunk rows, without embeddings.

    Issue #82 resumability rests on this: chunk texts live in Postgres
    before embedding starts, so a restart mid-ingestion leaves a job
    that can resume embedding the missing slices — the source PDF
    never has to be re-uploaded and completed slices are never
    re-embedded. Idempotent: rows that already exist (a previous
    attempt staged some or all slices) are left untouched and only
    missing chunk rows are inserted, slice by slice. Staged chunks
    are NOT searchable: retrieval excludes every document whose job
    has not succeeded, and the list labels it processing/failed.
    """
    chunks = list(version.chunks)
    for start in range(0, max(len(chunks), 1), INGEST_SLICE_SIZE):
        slice_chunks = chunks[start : start + INGEST_SLICE_SIZE]
        session = session_factory()
        try:
            existing_version = session.get(DocumentVersionRow, version.version_id)
            if existing_version is None:
                _add_document_and_version(session, document, version)
            elif existing_version.document_id != document.document_id:
                raise ValueError(
                    "Version id already belongs to a different document."
                )
            if slice_chunks:
                existing_ids = {
                    row_id
                    for (row_id,) in session.query(ChunkRow.id)
                    .filter(
                        ChunkRow.id.in_([chunk.chunk_id for chunk in slice_chunks])
                    )
                    .all()
                }
                for chunk in slice_chunks:
                    if chunk.chunk_id not in existing_ids:
                        session.add(_chunk_row(chunk, version.version_id))
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    # Prune orphan chunk rows from an earlier chunking of this
    # version (chunker drift across deploys): staged must end exactly
    # equal to this version's chunks or resume can never succeed.
    session = session_factory()
    try:
        expected_ids = {chunk.chunk_id for chunk in chunks}
        orphan_ids = [
            row_id
            for (row_id,) in session.query(ChunkRow.id)
            .filter(ChunkRow.document_version_id == version.version_id)
            .all()
            if row_id not in expected_ids
        ]
        if orphan_ids:
            session.query(ChunkEmbeddingRow).filter(
                ChunkEmbeddingRow.chunk_id.in_(orphan_ids)
            ).delete(synchronize_session=False)
            session.query(ChunkRow).filter(ChunkRow.id.in_(orphan_ids)).delete(
                synchronize_session=False
            )
            session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    return StoredDocument(
        document_id=document.document_id,
        version_id=version.version_id,
        chunk_count=len(chunks),
        duplicate=False,
    )


def staged_chunk_count(session_factory, version_id: str) -> int:
    """How many chunk rows are staged for ``version_id`` (#82)."""
    session = session_factory()
    try:
        return (
            session.query(func.count(ChunkRow.id))
            .filter(ChunkRow.document_version_id == version_id)
            .scalar()
            or 0
        )
    finally:
        session.close()


def embedded_chunk_count(session_factory, version_id: str) -> int:
    """How many staged chunks already have an embedding row (#82)."""
    session = session_factory()
    try:
        return (
            session.query(func.count(func.distinct(ChunkEmbeddingRow.chunk_id)))
            .join(ChunkRow, ChunkRow.id == ChunkEmbeddingRow.chunk_id)
            .filter(ChunkRow.document_version_id == version_id)
            .scalar()
            or 0
        )
    finally:
        session.close()


def pending_embedding_slice(
    session_factory, version_id: str, *, limit: int = INGEST_SLICE_SIZE
) -> list[tuple[str, str, str]]:
    """Next staged chunks with no embedding yet, in document order.

    Returns ``(chunk_id, text, representation_version)`` triples. This
    is the resume cursor: completed slices have embedding rows and
    are never returned again, so they are never re-embedded. One
    bounded outer-join query per slice (not a full-corpus load).
    """
    session = session_factory()
    try:
        rows = (
            session.query(
                ChunkRow.id, ChunkRow.text, ChunkRow.representation_version
            )
            .outerjoin(
                ChunkEmbeddingRow, ChunkEmbeddingRow.chunk_id == ChunkRow.id
            )
            .filter(
                ChunkRow.document_version_id == version_id,
                ChunkEmbeddingRow.id.is_(None),
            )
            .order_by(ChunkRow.ordinal, ChunkRow.id)
            .limit(limit)
            .all()
        )
        return [(chunk_id, text, rep) for chunk_id, text, rep in rows]
    finally:
        session.close()


def persist_embedding_slice(
    session_factory,
    items: Sequence[tuple[str, str, Sequence[float]]],
    *,
    model_provider: str = "",
    model_name: str = "",
) -> int:
    """Write embedding rows for one slice, idempotently (#82).

    ``items`` are ``(chunk_id, representation_version, vector)``. A
    chunk that already has an embedding row is skipped, so replaying
    a slice after a crash between embed and commit — or a duplicated
    worker — cannot create duplicate vectors. Returns rows inserted.
    """
    if not items:
        return 0
    session = session_factory()
    try:
        existing_ids = {
            row_id
            for (row_id,) in session.query(ChunkEmbeddingRow.chunk_id)
            .filter(
                ChunkEmbeddingRow.chunk_id.in_([chunk_id for chunk_id, _, _ in items])
            )
            .all()
        }
        inserted = 0
        for chunk_id, representation, vector in items:
            if chunk_id in existing_ids:
                continue
            session.add(
                ChunkEmbeddingRow(
                    chunk_id=chunk_id,
                    model_provider=model_provider,
                    model_name=model_name,
                    representation_version=representation,
                    dimensions=len(vector),
                    vector=list(vector),
                )
            )
            inserted += 1
        session.commit()
        return inserted
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def discard_mismatched_embeddings(
    session_factory,
    version_id: str,
    *,
    model_provider: str,
    model_name: str,
) -> int:
    """Drop embeddings from a different model before resuming (#82).

    Vectors from two models are not comparable; a resume under a new
    model must re-embed everything rather than mix. Same-model
    embeddings (the normal restart/retry case) are untouched, so
    completed slices keep their no-re-embed guarantee. Returns rows
    deleted. Only called for non-searchable (processing/failed) jobs.
    """
    if not model_name:
        return 0
    session = session_factory()
    try:
        chunk_ids = [
            row_id
            for (row_id,) in session.query(ChunkRow.id)
            .filter(ChunkRow.document_version_id == version_id)
            .all()
        ]
        if not chunk_ids:
            return 0
        mismatched = (
            session.query(func.count(ChunkEmbeddingRow.id))
            .filter(
                ChunkEmbeddingRow.chunk_id.in_(chunk_ids),
                (ChunkEmbeddingRow.model_provider != model_provider)
                | (ChunkEmbeddingRow.model_name != model_name),
            )
            .scalar()
            or 0
        )
        if not mismatched:
            return 0
        deleted = (
            session.query(ChunkEmbeddingRow)
            .filter(ChunkEmbeddingRow.chunk_id.in_(chunk_ids))
            .delete(synchronize_session=False)
        )
        session.commit()
        return deleted
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def delete_document(
    session_factory,
    document_id: str,
    *,
    workspace_id: str | None = None,
    include_job: bool = False,
) -> bool:
    """Delete a document and everything attached, in one transaction.

    With ``workspace_id`` set (the API delete path, issue #94) the
    delete only happens when the document — or its job, for a
    job-only row — belongs to that workspace; otherwise nothing is
    deleted and False is returned, indistinguishable from absent.
    ``include_job`` also removes the ingestion job row so a deleted
    document does not resurface as a job-only list row. Internal
    cleanup callers omit both and keep the old behaviour.
    """
    session = session_factory()
    try:
        if workspace_id is not None:
            doc_ws = (
                session.query(DocumentRow.workspace_id)
                .filter_by(id=document_id)
                .scalar()
            )
            job_ws = (
                session.query(IngestionJobRow.workspace_id)
                .filter_by(document_id=document_id)
                .scalar()
            )
            if doc_ws is None and job_ws is None:
                return False
            if (doc_ws is not None and doc_ws != workspace_id) or (
                job_ws is not None and job_ws != workspace_id
            ):
                return False
        version_ids = [
            row_id
            for (row_id,) in session.query(DocumentVersionRow.id)
            .filter_by(document_id=document_id)
            .all()
        ]
        if version_ids:
            chunk_ids = [
                row_id
                for (row_id,) in session.query(ChunkRow.id)
                .filter(ChunkRow.document_version_id.in_(version_ids))
                .all()
            ]
            if chunk_ids:
                session.query(ChunkEmbeddingRow).filter(
                    ChunkEmbeddingRow.chunk_id.in_(chunk_ids)
                ).delete(synchronize_session=False)
                session.query(ChunkRow).filter(ChunkRow.id.in_(chunk_ids)).delete(
                    synchronize_session=False
                )
            session.query(DocumentVersionRow).filter(
                DocumentVersionRow.id.in_(version_ids)
            ).delete(synchronize_session=False)
        doc_delete = session.query(DocumentRow).filter_by(id=document_id)
        job_delete = session.query(IngestionJobRow).filter_by(
            document_id=document_id
        )
        if workspace_id is not None:
            doc_delete = doc_delete.filter(
                DocumentRow.workspace_id == workspace_id
            )
            job_delete = job_delete.filter(
                IngestionJobRow.workspace_id == workspace_id
            )
        doc_delete.delete(synchronize_session=False)
        if include_job:
            job_delete.delete(synchronize_session=False)
        session.commit()
        return True
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def workspace_document_count(session_factory, workspace_id: str) -> int:
    session = session_factory()
    try:
        return (
            session.query(func.count(DocumentRow.id))
            .filter(DocumentRow.workspace_id == workspace_id)
            .scalar()
            or 0
        )
    finally:
        session.close()


def export_workspace(session_factory, workspace_id: str) -> list[dict]:
    """All documents + chunk texts in ONE workspace (issue #94 export).

    Owner-only by construction: the workspace filter is in SQL and
    callers pass the authenticated user's own workspace id. Embeddings
    are not exported (derived data, large); text + lineage is the
    user's data."""
    session = session_factory()
    try:
        documents = []
        doc_rows = (
            session.query(DocumentRow)
            .filter(DocumentRow.workspace_id == workspace_id)
            .order_by(DocumentRow.created_at, DocumentRow.id)
            .all()
        )
        for doc in doc_rows:
            versions = []
            for version in doc.versions:
                chunks = (
                    session.query(ChunkRow)
                    .filter(ChunkRow.document_version_id == version.id)
                    .order_by(ChunkRow.ordinal, ChunkRow.id)
                    .all()
                )
                versions.append(
                    {
                        "version_id": version.id,
                        "content_hash": version.content_hash,
                        "chunks": [
                            {
                                "chunk_id": chunk.id,
                                "ordinal": chunk.ordinal,
                                "page_start": chunk.page_start,
                                "page_end": chunk.page_end,
                                "text": chunk.text,
                            }
                            for chunk in chunks
                        ],
                    }
                )
            documents.append(
                {
                    "document_id": doc.id,
                    "status": "stored",
                    "title": doc.title,
                    "filename": (doc.metadata_json or {}).get("filename"),
                    "created_at": (
                        doc.created_at.isoformat() if doc.created_at else None
                    ),
                    "versions": versions,
                }
            )
        # Job-only rows (failed/processing before staging finished)
        # are the owner's data too: export names them honestly with
        # no chunk text rather than omitting them silently.
        known = {doc["document_id"] for doc in documents}
        for job in (
            session.query(IngestionJobRow)
            .filter(IngestionJobRow.workspace_id == workspace_id)
            .order_by(IngestionJobRow.created_at, IngestionJobRow.document_id)
            .all()
        ):
            if job.document_id not in known:
                documents.append(
                    {
                        "document_id": job.document_id,
                        "title": _filename_title(job.filename),
                        "filename": job.filename,
                        "status": job.status,
                        "created_at": (
                            job.created_at.isoformat()
                            if job.created_at
                            else None
                        ),
                        "versions": [],
                    }
                )
        return documents
    finally:
        session.close()


def _cleanup_partial_document(session_factory, document_id: str) -> None:
    """Best-effort removal of a partially ingested document. A cleanup
    failure is logged and swallowed so it can never mask the original
    ingestion error that triggered the cleanup."""
    try:
        delete_document(session_factory, document_id)
    except Exception:
        logger.exception(
            "Failed to clean up partially ingested document %s", document_id
        )


def persist_document_sliced(
    session_factory,
    document: Document,
    version: DocumentVersion,
    *,
    embed_slice: Callable[[list[str]], Sequence[Sequence[float]]],
    model_provider: str = "",
    model_name: str = "",
) -> StoredDocument:
    """Persist ``document`` + ``version`` in bounded slices (GT-10).

    For each slice of at most :data:`INGEST_SLICE_SIZE` chunks, ``embed_slice``
    is called with just that slice's texts and the returned vectors are
    committed together with the slice's chunk rows in their own transaction.
    Peak memory and per-statement size therefore stay flat as documents
    grow, unlike :func:`persist_document`, whose single transaction grows
    with the document.

    The operation is atomic from the caller's point of view: if embedding
    or persistence fails for any slice, the partially stored document is
    deleted and the original exception re-raised unchanged. A version with
    the same ``content_hash`` already stored short-circuits before any
    embedding call, exactly like the duplicate pre-check in the API.
    """
    existing = find_stored_version(
        session_factory, version.content_hash, document.workspace_id
    )
    if existing is not None:
        return existing

    chunks = list(version.chunks)
    slices = [
        chunks[start : start + INGEST_SLICE_SIZE]
        for start in range(0, len(chunks), INGEST_SLICE_SIZE)
    ] or [[]]
    try:
        for index, slice_chunks in enumerate(slices):
            vectors: Sequence[Sequence[float]] = []
            if slice_chunks:
                vectors = embed_slice([chunk.text for chunk in slice_chunks])
                if len(vectors) != len(slice_chunks):
                    raise ValueError(
                        f"Embedding callback returned {len(vectors)} vectors "
                        f"for {len(slice_chunks)} chunks."
                    )
            if index == 0:
                try:
                    _persist_slice(
                        session_factory,
                        document,
                        version,
                        slice_chunks,
                        vectors,
                        first=True,
                        model_provider=model_provider,
                        model_name=model_name,
                    )
                except IntegrityError:
                    # A concurrent upload of the same content won the race
                    # (ids are content-addressed, so its rows carry the same
                    # primary keys); treat this upload as the duplicate
                    # instead of failing it — and do NOT clean up, the rows
                    # now in the store are the winner's, not ours.
                    winner = find_stored_version(
                        session_factory, version.content_hash, document.workspace_id
                    )
                    if winner is None:
                        raise
                    return winner
            else:
                _persist_slice(
                    session_factory,
                    document,
                    version,
                    slice_chunks,
                    vectors,
                    first=False,
                    model_provider=model_provider,
                    model_name=model_name,
                )
    except Exception:
        _cleanup_partial_document(session_factory, document.document_id)
        raise
    return StoredDocument(
        document_id=document.document_id,
        version_id=version.version_id,
        chunk_count=len(chunks),
        duplicate=False,
    )
