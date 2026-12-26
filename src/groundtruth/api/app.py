from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from groundtruth.domain.models import Document
from groundtruth.evidence import jobs, store
from groundtruth.evidence.db import create_session_factory
from groundtruth.evidence.embeddings import (
    PROVIDER_NAME,
    EmbeddingError,
    EmbeddingProvider,
    GeminiEmbeddingProvider,
)
from groundtruth.generation import (
    EvidenceChunk,
    EvidencePassage,
    GeminiGenerationProvider,
    GenerationError,
    GenerationProvider,
    build_grounded_prompt,
    verify_self_contained_citations,
)
from groundtruth.generation.broad import (
    MAX_BROAD_DOCUMENTS,
    coverage_note,
    detect_broad_question,
    not_found_section_text,
    not_searched_section_text,
    sub_question,
    unverified_section_text,
)
from groundtruth.generation.declines import (
    ClosestPassage,
    build_decline,
    extract_not_found_parts,
    redact_internals,
    sanitize_not_found_labels,
    split_question_parts,
)
from groundtruth.generation.guidance import (
    guidance_examples,
    guidance_message,
    is_topicless_question,
)
from groundtruth.ingestion.pdf import PdfLoader, StructureAwareChunker
from groundtruth.retrieval import service as retrieval_service


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup recovery for stale ingestion jobs (issue #53).

    The ingestion worker is in-process, so a ``processing`` job cannot
    survive a restart by definition — yet before this handler such a
    row stayed ``processing`` forever, and a re-upload returned 202
    with no worker behind it. Recovering at startup restores the
    invariant every later request relies on: a ``processing`` job
    either has a live worker in this process or does not exist.
    Recovery is deliberately never fatal: if the store is unreachable
    at boot, the app still starts and the next restart retries.
    (``get_session_factory`` is defined below but resolved at call
    time, when the module is fully loaded.)
    """
    try:
        session_factory = get_session_factory()
        if session_factory is not None:
            recovered = jobs.recover_stale_processing_jobs(session_factory)
            if recovered:
                logging.getLogger(__name__).info(
                    "Recovered %d stale ingestion job(s)", recovered
                )
    except Exception:
        logging.getLogger(__name__).exception(
            "Stale ingestion-job recovery failed at startup"
        )
    yield


app = FastAPI(title="GroundTruth", version="0.1.0", lifespan=lifespan)

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB upload limit for the MVP.

STATIC_DIR = Path(__file__).parent / "static"


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=20_000)
    top_k: int = Field(default=10, ge=1, le=100)
    # Issue #65: optional single-document scope — when set, retrieval
    # considers ONLY this document's chunks. Kept for back-compat.
    document_id: str | None = Field(default=None, min_length=1, max_length=128)
    # Issue #70: optional multi-document scope — when set, retrieval
    # considers ONLY these documents' chunks. If both fields are sent
    # the scope is their union (never wider than what was named). An
    # explicitly empty list is rejected (422) rather than treated as
    # "all documents": selecting nothing must never silently widen
    # the scope. Any unknown id is rejected (404) before any other
    # path. Both unset means library-wide, exactly as before.
    document_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = (
        Field(default=None, min_length=1, max_length=100)
    )


class EvidenceItem(BaseModel):
    chunk_id: str
    document_id: str
    title: str | None = None
    filename: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    score: float  # Fused hybrid (RRF) score of the returned ranking.
    dense_score: float | None = None  # Raw dense cosine similarity for this chunk.
    lexical_rank: int | None = None
    dense_rank: int | None = None
    method: str
    snippet: str


class GuidanceInfo(BaseModel):
    """Topic-less question guidance (GT-61 objective 4): stored document
    titles and example-question templates derived from those titles
    only. Carries no summary content and no citations by design."""

    documents: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)


class CoverageItem(BaseModel):
    """Issue #67: one document's contribution to an answer's evidence
    set — the document id, its display title, and how many of the
    returned evidence chunks came from it. Computed server-side from
    the returned hits, so the UI strip cannot drift from the evidence
    the answer was actually grounded in."""

    document_id: str
    title: str | None = None
    chunk_count: int


class ClosestPassageItem(BaseModel):
    """Issue #69: the closest passage that still was not enough, in
    plain terms only — title, page, snippet. No chunk id, no score:
    a decline must not leak internals (GT-51)."""

    title: str
    page_start: int | None = None
    page_end: int | None = None
    snippet: str


class DeclineInfo(BaseModel):
    """Issue #69 structured decline: what was searched, the closest
    below-bar passage if any, and 2-3 narrower questions to try."""

    documents_in_scope: list[str] = Field(default_factory=list)
    closest: ClosestPassageItem | None = None
    suggestions: list[str] = Field(default_factory=list)


class PartialInfo(BaseModel):
    """Issue #69 partial answer: which parts of the question were
    answered from verified evidence and which were not found in the
    documents. Part text is the user's own wording (compound split)
    or the model's validated not-found label (single clause)."""

    answered_parts: list[str] = Field(default_factory=list)
    not_found_parts: list[str] = Field(default_factory=list)


class BroadSectionInfo(BaseModel):
    """Issue #71: one labelled sub-question of a broad answer — the
    document it sectioned, its status (``answered`` with verified
    citations, ``not_found`` when the document has no supporting
    evidence, ``unverified`` when a draft section was withheld), and
    the section text. Not-found/unverified text is server-written;
    the model is never asked to summarise a document that does not
    cover the topic."""

    document_id: str
    title: str
    sub_question: str
    status: str
    text: str
    citations: list[EvidenceItem] = Field(default_factory=list)


class BroadInfo(BaseModel):
    """Issue #71 broad answer structure: the topic, one sub-headed
    section per searched document, and the explicit "what this does
    not cover" note. Travels with ANSWERED/PARTIAL broad answers and
    with broad declines, so the UI renders sections instead of one
    flat summary."""

    topic: str
    sections: list[BroadSectionInfo] = Field(default_factory=list)
    coverage_note: str


class ScopeInfo(BaseModel):
    """Issue #70 scope header data: which documents this response
    actually searched, restated on every answer/decline/guidance so a
    wrong-document citation is easy to spot. ``label`` is the exact
    header line ("Searched: A, B" / "Searched: all documents");
    ``documents`` carries the same titles as a list, sanitised and
    capped exactly like a decline's ``documents_in_scope`` so the two
    can never disagree."""

    documents: list[str] = Field(default_factory=list)
    all_documents: bool = True
    label: str = "Searched: all documents"
    # Selected documents that were NOT searched (still processing,
    # failed, or no searchable text). Named, never silently dropped:
    # a ticked document missing from the header would read as
    # "searched, had nothing".
    excluded_documents: list[str] = Field(default_factory=list)
    # True when documents was capped at 10 + "and N more documents".
    truncated: bool = False


class QueryResponse(BaseModel):
    decision: str
    message: str
    scope: ScopeInfo | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    answer: str | None = None
    citations: list[EvidenceItem] = Field(default_factory=list)
    guidance: GuidanceInfo | None = None
    coverage: list[CoverageItem] = Field(default_factory=list)
    decline: DeclineInfo | None = None
    partial: PartialInfo | None = None
    broad: BroadInfo | None = None


class DocumentListItem(BaseModel):
    document_id: str
    title: str
    filename: str | None = None
    pages: int | None = None
    chunk_count: int
    created_at: datetime | None = None


class IngestionJobResponse(BaseModel):
    document_id: str
    version_id: str
    filename: str | None = None
    status: str
    chunks_done: int
    chunks_total: int
    error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


def schedule_ingestion(background_tasks: BackgroundTasks, fn, *args, **kwargs) -> None:
    """Schedule a background task, indirection point for tests.

    Production delegates to FastAPI's BackgroundTasks; tests override
    this function to capture the scheduled callable without running it,
    so the ``processing`` state is observable deterministically.
    """
    background_tasks.add_task(fn, *args, **kwargs)


@lru_cache(maxsize=4)
def _session_factory_for(database_url: str):
    return create_session_factory(database_url)[0]


def get_session_factory():
    """FastAPI dependency: the evidence-store session factory, or ``None``
    when ``DATABASE_URL`` is not configured. Tests override this dependency
    with a factory bound to a throwaway database."""
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        return None
    return _session_factory_for(database_url)


def get_embedding_provider() -> EmbeddingProvider | None:
    """FastAPI dependency: the configured embedding provider, or ``None``
    when no provider is configured (currently: ``GEMINI_API_KEY`` unset).
    Tests override this dependency with a deterministic fake provider."""
    if not os.getenv("GEMINI_API_KEY"):
        return None
    return GeminiEmbeddingProvider()


def get_generation_provider() -> GenerationProvider | None:
    """FastAPI dependency: the configured generation provider, or ``None``
    when no provider is configured (currently: ``GEMINI_API_KEY`` unset).
    Tests override this dependency with a deterministic fake provider."""
    if not os.getenv("GEMINI_API_KEY"):
        return None
    return GeminiGenerationProvider()


@app.get("/")
def index() -> FileResponse:
    """The one-page UI. A single static page; all data comes from the
    JSON API below, and the page renders document-derived text only via
    textContent (documents are untrusted input)."""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict[str, str]:
    if not os.getenv("DATABASE_URL"):
        raise HTTPException(status_code=503, detail="Evidence store is not configured.")
    return {"status": "ready"}


SessionFactoryDep = Annotated[Any, Depends(get_session_factory)]
EmbeddingProviderDep = Annotated[EmbeddingProvider | None, Depends(get_embedding_provider)]
GenerationProviderDep = Annotated[GenerationProvider | None, Depends(get_generation_provider)]

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/v1/documents", response_model=list[DocumentListItem])
def list_documents(session_factory: SessionFactoryDep) -> list[DocumentListItem]:
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    return [
        DocumentListItem(
            document_id=summary.document_id,
            title=summary.title,
            filename=summary.filename,
            pages=summary.pages,
            chunk_count=summary.chunk_count,
            created_at=summary.created_at,
        )
        for summary in store.list_documents(session_factory)
    ]


@app.post("/api/v1/documents")
async def ingest_document(
    file: UploadFile,
    background_tasks: BackgroundTasks,
    session_factory: SessionFactoryDep,
    embedding_provider: EmbeddingProviderDep,
):
    if file.content_type not in {"application/pdf", "application/octet-stream"}:
        raise HTTPException(status_code=415, detail="Only PDF uploads are supported in the MVP.")
    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded document is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded document exceeds the 25 MB limit.")
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document persistence is not configured: DATABASE_URL is not set.",
        )
    if embedding_provider is None:
        raise HTTPException(
            status_code=503,
            detail="Embeddings are not configured: GEMINI_API_KEY is not set.",
        )

    filename = file.filename or "document.pdf"
    try:
        parsed = PdfLoader().load_bytes(payload, filename=filename)
    except Exception as exc:  # pypdf raises PdfReadError and friends on bad input.
        raise HTTPException(status_code=422, detail=f"Could not parse PDF: {exc}") from exc

    # Ids are content-addressed so re-uploading identical bytes is idempotent.
    document_id = parsed.content_hash[:32]
    version_id = f"{document_id}:v1"
    version = StructureAwareChunker().chunk(parsed, version_id)
    if not version.chunks:
        raise HTTPException(
            status_code=422,
            detail="No extractable text found in the PDF; nothing to store.",
        )

    document = Document(
        document_id=document_id,
        title=parsed.title,
        source_type="pdf",
        source_uri=parsed.source_uri,
        created_at=datetime.now(UTC),
        metadata={"filename": filename, "pages": parsed.page_count},
        versions=(version,),
    )
    # A job row, when one exists, is the authority on this content's
    # state — it is checked BEFORE the version rows, because a
    # partially ingested document already has version rows committed
    # (slice 0) and must not be reported as a stored duplicate.
    job = jobs.get_ingestion_job(session_factory, document_id)
    if job is not None and job.status == "processing":
        return JSONResponse(
            status_code=202,
            content={
                "status": "processing",
                "document_id": document_id,
                "version_id": version_id,
                "filename": filename,
                "pages": parsed.page_count,
                "chunks": len(version.chunks),
            },
        )
    # A failed job's partial document was deleted by its worker, so the
    # content is ingestible again — but the duplicate check below must
    # be skipped for it (there are no rows to find, and the job row
    # itself is the record of this content).
    skip_duplicate_check = job is not None and job.status == "failed"
    if skip_duplicate_check:
        jobs.reset_ingestion_job(session_factory, document_id)
        job = None
    if not skip_duplicate_check:
        already = store.find_stored_version(session_factory, parsed.content_hash)
        if already is not None:
            return {
                "status": "stored",
                "document_id": already.document_id,
                "version_id": already.version_id,
                "filename": filename,
                "pages": parsed.page_count,
                "chunks": already.chunk_count,
                "duplicate": True,
            }
    # Small documents (one slice) stay synchronous, exactly as before:
    # same endpoint behaviour, same 200 payload. Large documents go
    # async (GT-11): the free-tier quota (~100 embedded items/minute)
    # makes their embedding take minutes, which no synchronous request
    # survives on Render's free edge — so the endpoint records a job,
    # returns 202, and the worker paces the slices in the background.
    model_provider = getattr(embedding_provider, "provider_name", PROVIDER_NAME)
    model_name = embedding_provider.model_name
    if len(version.chunks) <= store.INGEST_SLICE_SIZE:
        try:
            stored = store.persist_document_sliced(
                session_factory,
                document,
                version,
                embed_slice=embedding_provider.embed,
                model_provider=model_provider,
                model_name=model_name,
            )
        except EmbeddingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        # Defensive, and a no-op when no job row exists: a failed job
        # was reset above and the content fit in one slice after all,
        # so the document is complete and the job must not stay
        # "processing" and hide it.
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            status="succeeded",
            chunks_done=stored.chunk_count,
        )
        return {
            "status": "stored",
            "document_id": stored.document_id,
            "version_id": stored.version_id,
            "filename": filename,
            "pages": parsed.page_count,
            "chunks": stored.chunk_count,
            "duplicate": stored.duplicate,
        }
    jobs.create_ingestion_job(
        session_factory,
        document_id=document_id,
        version_id=version_id,
        filename=filename,
        chunks_total=len(version.chunks),
    )
    schedule_ingestion(
        background_tasks,
        jobs.run_ingestion_job,
        session_factory,
        embedding_provider,
        document,
        version,
        model_provider=model_provider,
        model_name=model_name,
    )
    return JSONResponse(
        status_code=202,
        content={
            "status": "processing",
            "document_id": document_id,
            "version_id": version_id,
            "filename": filename,
            "pages": parsed.page_count,
            "chunks": len(version.chunks),
        },
    )


@app.get(
    "/api/v1/documents/{document_id}/ingestion",
    response_model=IngestionJobResponse,
)
def ingestion_status(document_id: str, session_factory: SessionFactoryDep):
    """Report a background ingestion job, or 404 when the document has
    no job row (synchronous ingests never create one)."""
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    job = jobs.get_ingestion_job(session_factory, document_id)
    if job is None:
        raise HTTPException(
            status_code=404, detail="No ingestion job for this document."
        )
    return IngestionJobResponse(
        document_id=job.document_id,
        version_id=job.version_id,
        filename=job.filename,
        status=job.status,
        chunks_done=job.chunks_done,
        chunks_total=job.chunks_total,
        error=job.error,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


SNIPPET_CHARS = 300


def _closest_passage(hit) -> ClosestPassage | None:
    if hit is None:
        return None
    return ClosestPassage(
        title=hit.title or hit.filename or "Untitled document",
        page_start=hit.result.chunk.page_start,
        page_end=hit.result.chunk.page_end,
        snippet=hit.result.chunk.text[:SNIPPET_CHARS],
    )


def _requested_scope_ids(request: QueryRequest) -> list[str]:
    """The effective scope of a query: ``document_ids`` plus the
    legacy ``document_id``, unioned in request order, duplicates
    dropped. Empty means library-wide."""
    scope_ids: list[str] = []
    named = list(request.document_ids or [])
    if request.document_id is not None:
        named.append(request.document_id)
    for doc_id in named:
        if doc_id not in scope_ids:
            scope_ids.append(doc_id)
    return scope_ids


def _clean_titles(titles) -> list[str]:
    """Sanitise titles for user-facing scope text: collapse
    whitespace, redact internal-id shapes, cap length, and never
    emit a blank name."""
    return [
        (redact_internals(" ".join(title.split())) or "Untitled document")[:120]
        for title in titles
        if title
    ]


def _scope_info(
    titles,
    *,
    all_documents: bool,
    precapped: bool = False,
    excluded_titles=(),
    nothing_searched: bool = False,
) -> ScopeInfo:
    """Build the scope header from searched titles, sanitised and
    capped the same way ``build_decline`` caps ``documents_in_scope``
    (10 titles, then "and N more documents") so header and decline
    always name the same set. ``precapped`` is for titles that came
    out of ``build_decline`` already sanitised/capped.

    ``nothing_searched`` is for declines where no search happened
    (empty store, not configured, everything still processing): the
    header must not claim "Searched: ..." above a message saying the
    opposite. ``excluded_titles`` names ticked documents that were
    not searched, appended to the label."""
    if precapped:
        documents = list(titles)
        truncated = bool(
            documents
            and documents[-1].startswith("and ")
            and documents[-1].endswith("more documents")
        )
    else:
        documents = _clean_titles(titles)
        truncated = len(documents) > 10
        if truncated:
            documents = documents[:10] + [
                f"and {len(documents) - 10} more documents"
            ]
    excluded = _clean_titles(excluded_titles)
    if nothing_searched:
        label = (
            "Not searched yet: " + ", ".join(documents)
            if documents
            else "Searched: nothing yet"
        )
    elif all_documents:
        label = "Searched: all documents"
    elif documents:
        label = "Searched: " + ", ".join(documents)
    else:
        # Scoped, but no titles are known: name the shape of the
        # scope, never claim "all documents".
        label = "Searched: selected documents"
    if excluded and not nothing_searched:
        label += " (not searched yet: " + ", ".join(excluded) + ")"
    return ScopeInfo(
        documents=documents,
        all_documents=all_documents,
        label=label,
        excluded_documents=excluded,
        truncated=truncated,
    )


def _decline_response(
    *,
    question: str,
    kind: str,
    searched_titles,
    closest_hit=None,
    all_documents: bool = True,
    excluded_titles=(),
    broad: BroadInfo | None = None,
) -> QueryResponse:
    """Issue #69: every abstention is a structured decline — plain
    message, documents searched, closest below-bar passage if any,
    and narrower questions. Built in code; generation is never
    consulted to explain a decline, so it cannot fabricate."""
    decline = build_decline(
        question=question,
        kind=kind,
        searched_titles=list(searched_titles),
        closest=_closest_passage(closest_hit),
    )
    return QueryResponse(
        decision="ABSTAIN",
        message=decline.message,
        # Issue #70: the scope header on a decline is built from the
        # decline's own searched list, so header and
        # documents_in_scope are identical by construction.
        scope=_scope_info(
            decline.searched_documents,
            all_documents=all_documents,
            precapped=True,
            excluded_titles=excluded_titles,
            # Kinds where no search actually ran must not get a
            # "Searched: ..." header above a message saying so.
            nothing_searched=kind
            in {"empty", "not_configured", "processing", "no_chunks", "no_embeddings"},
        ),
        decline=DeclineInfo(
            documents_in_scope=list(decline.searched_documents),
            closest=(
                ClosestPassageItem(
                    title=decline.closest.title,
                    page_start=decline.closest.page_start,
                    page_end=decline.closest.page_end,
                    snippet=decline.closest.snippet,
                )
                if decline.closest is not None
                else None
            ),
            suggestions=list(decline.suggestions),
        ),
        broad=broad,
    )


def _evidence_items(hits) -> list[EvidenceItem]:
    return [
        EvidenceItem(
            chunk_id=hit.result.chunk.chunk_id,
            document_id=hit.document_id,
            title=hit.title,
            filename=hit.filename,
            page_start=hit.result.chunk.page_start,
            page_end=hit.result.chunk.page_end,
            score=hit.result.score,
            dense_score=hit.dense_score,
            lexical_rank=hit.result.lexical_rank,
            dense_rank=hit.result.dense_rank,
            method=hit.result.method,
            snippet=hit.result.chunk.text[:SNIPPET_CHARS],
        )
        for hit in hits
    ]


def _coverage_items(hits) -> list[CoverageItem]:
    """Per-document chunk counts over an evidence set (issue #67),
    recomputed from the hits actually returned so a merged partial
    answer's strip cannot drift from its evidence."""
    counts: dict[str, int] = {}
    titles: dict[str, str | None] = {}
    for hit in hits:
        counts[hit.document_id] = counts.get(hit.document_id, 0) + 1
        titles[hit.document_id] = hit.title
    return [
        CoverageItem(
            document_id=doc_id, title=titles[doc_id], chunk_count=count
        )
        for doc_id, count in sorted(
            counts.items(), key=lambda item: (-item[1], titles[item[0]] or item[0])
        )
    ]


def _broad_query_response(
    *,
    request: QueryRequest,
    topic: str,
    subject: str | None = None,
    session_factory,
    scope_ids: list[str],
    run_search,
    generation_provider,
) -> QueryResponse | None:
    """Issue #71: answer a topic-scoped broad question as labelled
    per-document sub-questions, never one flat summary.

    Decomposition is deterministic: one sub-question per document in
    scope (at most ``MAX_BROAD_DOCUMENTS``), each retrieved and
    dense-gated on its own, each generated and citation-verified on
    its own evidence. Documents without supporting evidence get a
    server-written not-found section and are never sent to the model;
    a section whose draft fails verification is withheld, not shown.
    Scope (#70) is structural: sections exist only for selected (or,
    unscoped, stored) documents, and each section searches exactly
    its own document, so no section can cite outside the selection.

    Returns ``None`` when there is nothing searchable to section
    (empty library, or every selected document still processing) so
    the normal path produces its honest empty/processing decline.
    """
    stored = store.list_documents(session_factory)
    excluded_titles: list[str] = []
    if scope_ids:
        by_id = {doc.document_id: doc for doc in stored}
        candidates = [by_id[doc_id] for doc_id in scope_ids if doc_id in by_id]
        missing = [doc_id for doc_id in scope_ids if doc_id not in by_id]
        if missing:
            known_titles = store.document_titles(session_factory, missing)
            excluded_titles = _clean_titles(
                [known_titles.get(doc_id) or "Untitled document" for doc_id in missing]
            )
    else:
        candidates = stored
        # Library-wide sections must not silently omit a document
        # still processing: name it as not searched yet, exactly as
        # the scoped path does (issue #70 honesty invariant).
        excluded_titles = _clean_titles(
            store.incomplete_document_titles(session_factory)
        )
    if subject is not None:
        # A named subject ("what does alpha say about ...?") sections
        # only that document; a subject matching no stored title in
        # scope (a person, an unselected document) stays on the
        # normal path instead of silently sectioning everything.
        wanted = " ".join(subject.split()).lower()
        matched = [
            doc
            for doc in candidates
            if " ".join((doc.title or "").split()).lower() == wanted
        ]
        if not matched:
            return None
        candidates = matched[:1]
        excluded_titles = []
    if not candidates:
        return None
    sectioned = candidates[:MAX_BROAD_DOCUMENTS]
    unsectioned_count = len(candidates) - len(sectioned)
    # Bound total evidence and cost: sections share the requested
    # top_k, and there are at most MAX_BROAD_DOCUMENTS embedding and
    # generation calls (free-tier quota, see broad.py).
    per_section_top_k = max(1, request.top_k // len(sectioned))

    sections: list[BroadSectionInfo] = []
    outcomes = []
    pending: list[tuple[int, object]] = []
    for doc in sectioned:
        title = (_clean_titles([doc.title]) or ["Untitled document"])[0]
        question = sub_question(title, topic)
        # Retrieval and generation ask about the topic only: the
        # stored title is uploader-controlled text, so it stays in
        # the evidence blocks' Source line (DATA region) and out of
        # the embedded query and the prompt's question region, where
        # a long or instruction-shaped title could sink the dense
        # gate or steer the model. The labelled sub-question is the
        # display heading.
        outcome = run_search(
            f"What does the document say about {topic}?",
            per_section_top_k,
            [doc.document_id],
        )
        outcomes.append(outcome)
        if outcome.sufficient:
            pending.append((len(sections), outcome))
            sections.append(
                BroadSectionInfo(
                    document_id=doc.document_id,
                    title=title,
                    sub_question=question,
                    status="answered",
                    text="",
                )
            )
        elif outcome.kind in {"no_embeddings", "no_chunks", "processing", "empty"}:
            # Never actually searched: saying "no evidence was found"
            # would be false. Named as not searched yet instead.
            sections.append(
                BroadSectionInfo(
                    document_id=doc.document_id,
                    title=title,
                    sub_question=question,
                    status="not_searched",
                    text=not_searched_section_text(title, topic),
                )
            )
        else:
            sections.append(
                BroadSectionInfo(
                    document_id=doc.document_id,
                    title=title,
                    sub_question=question,
                    status="not_found",
                    text=not_found_section_text(title, topic),
                )
            )
    searched_titles = [
        section.title for section in sections if section.status != "not_searched"
    ]
    not_searched_titles = [
        section.title for section in sections if section.status == "not_searched"
    ]
    all_documents = (
        not scope_ids
        and subject is None
        and unsectioned_count == 0
        and not excluded_titles
        and not not_searched_titles
    )

    answered_hits = []
    seen_chunk_ids: set[str] = set()
    citations: list[EvidenceItem] = []
    cited_ids: set[str] = set()
    not_found_labels: list[str] = []
    if pending and generation_provider is None:
        raise HTTPException(
            status_code=503,
            detail="Answer generation is not configured: GEMINI_API_KEY is not set.",
        )
    for index, outcome in pending:
        section = sections[index]
        hits = list(outcome.hits)
        prompt = build_grounded_prompt(
            f"What does the document say about {topic}?", 
            [
                EvidencePassage(
                    chunk_id=hit.result.chunk.chunk_id,
                    text=hit.result.chunk.text,
                    title=hit.title,
                    page=hit.result.chunk.page_start,
                )
                for hit in hits
            ],
        )
        try:
            draft = generation_provider.generate(prompt)
        except GenerationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        split = extract_not_found_parts(draft)
        labels = sanitize_not_found_labels(split.not_found, request.question)
        if not split.valid or (not split.body and not split.not_found):
            logger.warning(
                "Broad section draft for %s withheld (malformed or empty).",
                section.title,
            )
            section.status = "unverified"
            section.text = unverified_section_text(section.title, topic)
            continue
        if not split.body:
            # The model found nothing it could support in this
            # document despite the gate: a not-found section, with
            # its validated labels in the coverage note.
            section.status = "not_found"
            section.text = not_found_section_text(section.title, topic)
            not_found_labels.extend(labels)
            continue
        verification = verify_self_contained_citations(
            split.body,
            {
                hit.result.chunk.chunk_id: EvidenceChunk(
                    chunk_id=hit.result.chunk.chunk_id,
                    title=hit.title,
                    page_start=hit.result.chunk.page_start,
                    page_end=hit.result.chunk.page_end,
                    text=hit.result.chunk.text,
                )
                for hit in hits
            },
        )
        if not verification.ok:
            logger.warning(
                "Broad section citation verification failed for %s: %s",
                section.title,
                verification.reason,
            )
            section.status = "unverified"
            section.text = unverified_section_text(section.title, topic)
            continue
        # Labels travel in the coverage note and partial info, not
        # duplicated inside the section text as well.
        section.text = split.body
        not_found_labels.extend(labels)
        evidence_by_id = {item.chunk_id: item for item in _evidence_items(hits)}
        section.citations = [
            evidence_by_id[chunk_id] for chunk_id in verification.cited_ids
        ]
        for hit in hits:
            if hit.result.chunk.chunk_id not in seen_chunk_ids:
                seen_chunk_ids.add(hit.result.chunk.chunk_id)
                answered_hits.append(hit)
        for item in section.citations:
            if item.chunk_id not in cited_ids:
                cited_ids.add(item.chunk_id)
                citations.append(item)

    deduped_labels: list[str] = []
    for label in not_found_labels:
        if label.lower() not in {item.lower() for item in deduped_labels}:
            deduped_labels.append(label)
    note = coverage_note(
        topic=topic,
        not_found_titles=[s.title for s in sections if s.status == "not_found"],
        unverified_titles=[s.title for s in sections if s.status == "unverified"],
        excluded_titles=excluded_titles + not_searched_titles,
        unsectioned_count=unsectioned_count,
        not_found_labels=deduped_labels[:3],
        scoped=bool(scope_ids),
    )
    broad = BroadInfo(topic=topic, sections=sections, coverage_note=note)
    answered = [section for section in sections if section.status == "answered"]

    def broad_decline(kind, searched, closest_hit=None):
        response = _decline_response(
            question=request.question,
            kind=kind,
            searched_titles=searched,
            closest_hit=closest_hit,
            all_documents=all_documents,
            excluded_titles=(
                excluded_titles + not_searched_titles
                if searched_titles
                else excluded_titles
            ),
            broad=broad,
        )
        if response.decline is not None:
            # Never suggest re-asking a sub-question that was just
            # declined section by section.
            asked = {section.sub_question for section in sections}
            suggestions = [
                item for item in response.decline.suggestions if item not in asked
            ]
            if len(suggestions) < 2:
                suggestions.append(
                    "Ask about one specific fact, name, date, or page "
                    "instead of the whole topic."
                )
            response.decline.suggestions = suggestions[:3]
        return response

    if not answered:
        if pending:
            kind = (
                "verification_failed"
                if any(s.status == "unverified" for s in sections)
                else "not_found"
            )
            return broad_decline(kind, searched_titles)
        if not searched_titles:
            # Nothing was actually searched (no embeddings / no
            # searchable text anywhere): the decline names the
            # documents as not searched yet, never as searched.
            kind = outcomes[0].kind if outcomes else "no_embeddings"
            return broad_decline(kind, not_searched_titles)
        closest_outcome = max(
            outcomes,
            key=lambda outcome: (
                outcome.best_dense_score
                if outcome.best_dense_score is not None
                else float("-inf")
            ),
        )
        logger.info(
            "Broad query abstained (%s): %s",
            closest_outcome.kind,
            closest_outcome.reason,
        )
        if not_searched_titles:
            # Searched documents came up short AND others could not
            # be searched: neither plain wording alone is true.
            return broad_decline(
                "partially_unsearchable",
                searched_titles,
                closest_hit=closest_outcome.closest_hit,
            )
        return broad_decline(
            closest_outcome.kind,
            searched_titles,
            closest_hit=closest_outcome.closest_hit,
        )

    is_partial = (
        len(answered) < len(sections)
        or bool(deduped_labels)
        or unsectioned_count > 0
        or bool(excluded_titles)
    )
    total_documents = len(sections) + unsectioned_count + len(excluded_titles)
    # The assembled answer keeps the sub-headings and the coverage
    # note inside the text itself, so a copy-paste keeps the labelled
    # structure and the honest boundary.
    answer = "\n\n".join(
        f"## {section.sub_question}\n{section.text}" for section in sections
    ) + f"\n\n{note}"
    return QueryResponse(
        decision="PARTIAL" if is_partial else "ANSWERED",
        message=(
            f'Answered about "{topic}" in {len(answered)} of '
            f"{total_documents} document(s); every citation was "
            "verified against the retrieved evidence."
        ),
        evidence=_evidence_items(answered_hits),
        answer=answer,
        citations=citations,
        coverage=_coverage_items(answered_hits),
        scope=_scope_info(
            searched_titles,
            all_documents=all_documents,
            excluded_titles=excluded_titles + not_searched_titles,
        ),
        partial=(
            PartialInfo(
                answered_parts=[s.sub_question for s in answered],
                not_found_parts=[
                    s.sub_question for s in sections if s.status != "answered"
                ]
                + [f"{title} (not searched yet)" for title in excluded_titles]
                + (
                    [f"{unsectioned_count} more document(s) not sectioned"]
                    if unsectioned_count
                    else []
                )
                + deduped_labels[:3],
            )
            if is_partial
            else None
        ),
        broad=broad,
    )


@app.post("/api/v1/query", response_model=QueryResponse)
def query(
    request: QueryRequest,
    session_factory: SessionFactoryDep,
    embedding_provider: EmbeddingProviderDep,
    generation_provider: GenerationProviderDep,
) -> QueryResponse:
    # Trust behavior: until an evidence store is configured, never fabricate an answer.
    scope_ids = _requested_scope_ids(request)
    if session_factory is None:
        return _decline_response(
            question=request.question,
            kind="not_configured",
            searched_titles=[],
            all_documents=not scope_ids,
        )
    # Issues #65/#70: an unknown scope id fails loudly before any
    # other path runs — including guidance — so no path can silently
    # answer from a document the user did not scope to, and an unknown
    # id in a multi-document selection is never quietly dropped.
    if scope_ids:
        existing = store.existing_document_ids(session_factory, scope_ids)
        for doc_id in scope_ids:
            if doc_id not in existing:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Unknown document id: {doc_id}; no scoped "
                        "search was performed."
                    ),
                )
    # GT-61 objective 4: a topic-less question has nothing to ground an
    # answer in, so it gets guidance instead of a bare decline — but
    # only when something is actually stored (an empty library still
    # takes the normal path and its honest empty-store abstention).
    # Guidance needs no embedding or generation provider, so it is
    # answered before either is consulted. A scoped question gets
    # guidance about the scoped document only; a scoped document still
    # processing is not listed, so it falls through to the normal path
    # and its scoped "still being ingested" abstention.
    if is_topicless_question(request.question):
        stored = store.list_documents(session_factory)
        excluded_titles: list[str] = []
        if scope_ids:
            by_id = {doc.document_id: doc for doc in stored}
            stored = [by_id[doc_id] for doc_id in scope_ids if doc_id in by_id]
            # Ticked but not listed = still processing/failed. Name
            # them as not searched instead of dropping them silently.
            missing = [doc_id for doc_id in scope_ids if doc_id not in by_id]
            if missing:
                known_titles = store.document_titles(session_factory, missing)
                excluded_titles = [
                    known_titles.get(doc_id) or "Untitled document"
                    for doc_id in missing
                ]
        if stored:
            # Guidance titles/examples get the same sanitisation as
            # the scope header above them: a title carrying an
            # internal-id shape must not echo it back verbatim.
            titles = _clean_titles([doc.title for doc in stored])
            return QueryResponse(
                decision="GUIDANCE",
                message=guidance_message(len(titles), scoped=bool(scope_ids)),
                scope=_scope_info(
                    titles,
                    all_documents=not scope_ids,
                    excluded_titles=excluded_titles,
                ),
                guidance=GuidanceInfo(
                    documents=titles, examples=guidance_examples(titles)
                ),
            )
    if embedding_provider is None:
        raise HTTPException(
            status_code=503,
            detail="Embeddings are not configured: GEMINI_API_KEY is not set.",
        )

    def run_search(text: str, top_k: int, doc_ids=None):
        try:
            return retrieval_service.search(
                session_factory,
                embedding_provider,
                text,
                top_k=top_k,
                document_ids=(scope_ids if doc_ids is None else doc_ids) or None,
            )
        except retrieval_service.UnknownDocumentError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmbeddingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Issue #69 partial answers: a visibly compound question is split
    # in code and each part is retrieved and gated on its own. Only
    # parts that clear the dense gate are ever sent to generation;
    # parts that fail are labelled not found by the server, so the
    # model is never asked to answer what the evidence does not
    # support. A single-part question takes the original path below
    # with exactly one search, as before.
    parts = split_question_parts(request.question)
    # Issue #71: a topic-scoped broad question ("what does this say
    # about X?") is decomposed into labelled per-document
    # sub-questions instead of one flat summary. Only single-part
    # questions route here — a visibly compound question keeps the
    # #69 split below, and specific questions never match the broad
    # shapes. Returns None when nothing is searchable to section, so
    # the normal path's empty/processing decline still applies.
    if len(parts) == 1:
        broad_question = detect_broad_question(request.question)
        if broad_question is not None:
            broad_response = _broad_query_response(
                request=request,
                topic=broad_question.topic,
                subject=broad_question.subject,
                session_factory=session_factory,
                scope_ids=scope_ids,
                run_search=run_search,
                generation_provider=generation_provider,
            )
            if broad_response is not None:
                return broad_response
    # Bound total evidence: a compound question shares the requested
    # top_k across its parts instead of multiplying it (and with it
    # the generation prompt) by the part count.
    per_part_top_k = max(1, -(-request.top_k // len(parts)))
    outcomes = [run_search(part, per_part_top_k) for part in parts]

    def _merge_titles(lists) -> list[str]:
        """Merge per-part title lists keeping the largest count of
        each title any part reported — same-titled selected documents
        stay counted as two, and a document that became searchable
        between parts is not missing from the header."""
        merged: list[str] = []
        for titles in lists:
            seen: dict[str, int] = {}
            for title in titles:
                seen[title] = seen.get(title, 0) + 1
                if merged.count(title) < seen[title]:
                    merged.append(title)
        return merged

    searched_titles = _merge_titles([o.searched_titles for o in outcomes])
    excluded_titles = _merge_titles([o.excluded_titles for o in outcomes])
    supported = [
        (part, outcome)
        for part, outcome in zip(parts, outcomes, strict=True)
        if outcome.sufficient
    ]
    unsupported_parts = [
        part
        for part, outcome in zip(parts, outcomes, strict=True)
        if not outcome.sufficient
    ]
    # The generation provider is only consulted past this gate: every
    # abstention path above returns without calling it.
    if not supported:
        # Closest below-bar passage across the parts: the highest
        # best-dense score wins; ties keep the earliest part's.
        closest_outcome = max(
            outcomes,
            key=lambda outcome: (
                outcome.best_dense_score
                if outcome.best_dense_score is not None
                else float("-inf")
            ),
        )
        logger.info(
            "Query abstained (%s): %s", closest_outcome.kind, closest_outcome.reason
        )
        return _decline_response(
            question=request.question,
            kind=closest_outcome.kind,
            searched_titles=searched_titles,
            closest_hit=closest_outcome.closest_hit,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
        )
    if generation_provider is None:
        raise HTTPException(
            status_code=503,
            detail="Answer generation is not configured: GEMINI_API_KEY is not set.",
        )
    # Merge the supported parts' evidence, de-duplicated by chunk, in
    # part order. For a single-part question this is the outcome's
    # hit list unchanged.
    hits = []
    seen_chunk_ids: set[str] = set()
    for _part, outcome in supported:
        for hit in outcome.hits:
            if hit.result.chunk.chunk_id in seen_chunk_ids:
                continue
            seen_chunk_ids.add(hit.result.chunk.chunk_id)
            hits.append(hit)
    hits = hits[: request.top_k]
    evidence = _evidence_items(hits)
    # The prompt is built from the chunks' FULL text — the EvidenceItem
    # snippet is a display truncation and would ground answers in fragments.
    # Issue #68: each evidence block is labelled with its document title
    # and first page, so the model can cite self-containedly. Issue
    # #69: the prompt asks only the supported parts.
    prompt_question = " ".join(part for part, _outcome in supported)
    prompt = build_grounded_prompt(
        prompt_question,
        [
            EvidencePassage(
                chunk_id=hit.result.chunk.chunk_id,
                text=hit.result.chunk.text,
                title=hit.title,
                page=hit.result.chunk.page_start,
            )
            for hit in hits
        ],
    )
    try:
        draft = generation_provider.generate(prompt)
    except GenerationError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    # Issue #69 single-clause fallback: trailing not-found lines are
    # peeled off and validated before verification, so the supported
    # body is verified exactly like a full answer. A malformed
    # not-found line withholds the whole draft.
    split = extract_not_found_parts(draft)
    if not split.valid:
        logger.warning("Malformed not-found line in draft answer; withholding it.")
        return _decline_response(
            question=request.question,
            kind="verification_failed",
            searched_titles=searched_titles,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
        )
    if not split.body:
        # The model found nothing it could support (not-found lines
        # only, or an empty draft): an honest structured decline,
        # never the draft text presented as an answer.
        return _decline_response(
            question=request.question,
            kind="not_found" if split.not_found else "verification_failed",
            searched_titles=searched_titles,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
        )
    # Trust gate (issue #68): an answer is returned only if every citation
    # it makes is self-contained — Title, p.N: "verbatim quote" [chunk_id]
    # — and the title, page and quote match the retrieved chunk they name.
    # Unverifiable text is never returned as an answer; the query abstains
    # instead.
    verification = verify_self_contained_citations(
        split.body,
        {
            hit.result.chunk.chunk_id: EvidenceChunk(
                chunk_id=hit.result.chunk.chunk_id,
                title=hit.title,
                page_start=hit.result.chunk.page_start,
                page_end=hit.result.chunk.page_end,
                text=hit.result.chunk.text,
            )
            for hit in hits
        },
    )
    if not verification.ok:
        # GT-51: the detailed reason names internal chunk ids — it is
        # developer detail, so it goes to the server log only. The
        # user-facing decline must be plain words with no ids.
        logger.warning("Citation verification failed: %s", verification.reason)
        return _decline_response(
            question=request.question,
            kind="verification_failed",
            searched_titles=searched_titles,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
        )
    by_chunk_id = {item.chunk_id: item for item in evidence}
    citations = [by_chunk_id[chunk_id] for chunk_id in verification.cited_ids]
    # Issue #67: the coverage strip travels with the answer — per
    # document chunk counts over the returned evidence set.
    coverage = _coverage_items(hits)
    not_found_parts = [redact_internals(part) for part in unsupported_parts]
    # Model-written labels are constrained to short topics in the
    # user's own words; anything claim-shaped becomes one generic
    # label (see sanitize_not_found_labels).
    not_found_parts.extend(
        sanitize_not_found_labels(split.not_found, request.question)
    )
    deduped: list[str] = []
    for part in not_found_parts:
        if part.lower() not in {item.lower() for item in deduped}:
            deduped.append(part)
    not_found_parts = deduped[:4]
    if not_found_parts:
        # The label travels inside the answer text itself, so a
        # copy-paste keeps the honest boundary between what was
        # answered with receipts and what was not found.
        answer = split.body + "".join(
            f"\n\nNot found in your documents: {part}"
            for part in not_found_parts
        )
        return QueryResponse(
            decision="PARTIAL",
            message=(
                "Part of your question could be answered from verified "
                "evidence; the rest was not found in your documents."
            ),
            evidence=evidence,
            answer=answer,
            citations=citations,
            coverage=coverage,
            scope=_scope_info(
                searched_titles,
                all_documents=not scope_ids,
                excluded_titles=excluded_titles,
            ),
            partial=PartialInfo(
                answered_parts=(
                    [redact_internals(part) for part, _outcome in supported]
                    if unsupported_parts
                    else ["the supported part of your question"]
                ),
                not_found_parts=not_found_parts,
            ),
        )
    return QueryResponse(
        decision="ANSWERED",
        message=(
            f"Answered from {len(citations)} cited source(s); every citation "
            "was verified against the retrieved evidence."
        ),
        evidence=evidence,
        answer=split.body,
        citations=citations,
        coverage=coverage,
        scope=_scope_info(
            searched_titles,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
        ),
    )
