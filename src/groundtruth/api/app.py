from __future__ import annotations

import hashlib
import json
import logging
import threading
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text as sql_text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from groundtruth.api import pdf_ai, pdf_office, pdf_tools_server
from groundtruth.api.auth import (
    ANONYMOUS,
    PUBLIC_WORKSPACE_ID,
    AuthError,
    AuthUnavailable,
    Principal,
    auth_misconfigured,
    check_ai_global_rate,
    check_ai_tool_rate,
    check_pdf_tool_rate,
    check_query_rate,
    check_write_rate,
    configured_verifier,
    public_sign_in_config,
)
from groundtruth.api.observability import (
    CountingEmbeddingProvider,
    CountingGenerationProvider,
    QueryObservation,
)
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
from groundtruth.ingestion.pdf import (
    EncryptedPdfError,
    PdfLoader,
    StructureAwareChunker,
    TooManyPagesError,
)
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


class _UploadSizeLimitMiddleware:
    """Reject uploads whose declared Content-Length exceeds the size
    policy before multipart parsing spools the body (#80). Chunked
    bodies without a declared length are still bounded by the
    handler's capped read; this closes the common declared case."""

    def __init__(self, app):
        self.app = app

    async def _reject(self, send, status: int, detail: str) -> None:
        import json as _json

        body = _json.dumps({"detail": detail}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and str(scope.get("path", "")).startswith("/api/v1/pdf-tools/")
        ):
            # Issue #112: rate-limit, origin-check, and cap the body
            # by counting bytes as they arrive — before any parsing.
            # Chunked bodies get no free pass, and the buffered body
            # (<=26 MB) is parsed in memory by the endpoint, so tool
            # uploads never spool to disk.
            headers = dict(scope.get("headers") or [])
            origin = headers.get(b"origin", b"").decode("latin1")
            host = headers.get(b"host", b"").decode("latin1")
            if origin and host and origin.split("://", 1)[-1] != host:
                await self._reject(send, 403, "Cross-site tool requests are not accepted.")
                return
            client = scope.get("client") or (None, None)
            key = pdf_tools_server.caller_rate_key(
                headers.get(b"x-forwarded-for", b"").decode("latin1") or None,
                client[0],
            )
            if not check_pdf_tool_rate(key):
                await self._reject(
                    send,
                    429,
                    "Too many tool runs in a short time. Wait a minute and try again.",
                )
                return
            # AI routes carry extracted text only (<=60k chars), so
            # they get a far tighter body cap than file tools and
            # cannot make the server buffer 26 MB per request.
            body_cap = (
                512 * 1024
                if str(scope.get("path", "")).startswith("/api/v1/pdf-tools/ai-")
                else MAX_UPLOAD_BYTES + 1024 * 1024
            )
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                if message["type"] != "http.request":
                    continue
                body.extend(message.get("body", b""))
                if len(body) > body_cap:
                    await self._reject(
                        send, 413,
                        "This request is larger than the AI text limit."
                        if body_cap < MAX_UPLOAD_BYTES
                        else "This file is larger than the 25 MB server-tool limit.",
                    )
                    return
                if not message.get("more_body"):
                    break
            buffered = bytes(body)
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": buffered, "more_body": False}

            await self.app(scope, replay, send)
            return
        if scope.get("type") == "http" and scope.get("method") == "POST":
            headers = dict(scope.get("headers") or [])
            raw = headers.get(b"content-length")
            if raw is not None:
                try:
                    declared = int(raw)
                except ValueError:
                    declared = 0
                # Multipart framing overhead allowance.
                if declared > MAX_UPLOAD_BYTES + 1024 * 1024:
                    body = (
                        b'{"status":"rejected","state":"file_too_large",'
                        b'"reason":"This file is larger than the 25 MB '
                        b'upload limit. Split it into smaller PDFs and '
                        b'upload those instead.","detail":"This file is '
                        b'larger than the 25 MB upload limit. Split it '
                        b'into smaller PDFs and upload those instead.",'
                        b'"filename":null}'
                    )
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 413,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.app(scope, receive, send)


app.add_middleware(_UploadSizeLimitMiddleware)


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError):
    """Pydantic/FastAPI validation errors normally echo the submitted
    input — on pdf-tools routes that input can be document text, so
    it is never reflected back (issue #116 review). Other routes
    keep the default error shape (without this handler's wording)."""
    if request.url.path.startswith("/api/v1/pdf-tools/"):
        return JSONResponse(
            status_code=422,
            content={"detail": "That tool request could not be understood. "
                               "Check the file or text and try again."},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(status_code=422, content={"detail": exc.errors()})


# Content-Security-Policy (issue #102). The page is same-origin
# vanilla JS/CSS; the only third-party origin ever needed is Google
# Identity Services, and only when sign-in is configured (the UI
# loads it lazily — see app.js). The GIS allowances are exactly the
# ones Google documents for the button: the client script, the
# button/prompt iframes and server endpoints under /gsi/, and the
# GIS stylesheet. The sha256 source is the inline theme-before-paint
# script in index.html (no 'unsafe-inline' for scripts; a test
# recomputes the hash so editing that script forces a conscious
# policy update). Everything else stays 'self'/'none': document text
# is untrusted and rendered via textContent only, and this header is
# the browser-level backstop if that rule ever slips.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' "
    "'sha256-vxew+9yVvaZAQuHE7j/kVbAi6WNsddCq095C3JvjJ74=' "
    "https://accounts.google.com/gsi/client; "
    "style-src 'self' https://accounts.google.com/gsi/style; "
    "img-src 'self' data:; "
    "connect-src 'self' https://accounts.google.com/gsi/; "
    "frame-src https://accounts.google.com/gsi/; "
    # PDF loves me (#108): PDF.js renders pages in a same-origin
    # module worker vendored under /static/vendor/. No blob: or
    # other worker origins needed (verified in browser E2E).
    "worker-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """API responses may carry private workspace data: never let a
    shared cache store them (issue #94). Every response also carries
    the CSP above plus framing/sniffing/referrer hardening; COOP
    ``same-origin-allow-popups`` is what Google documents so the
    sign-in popup can talk back to this page when FedCM is off."""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    # FastAPI's Swagger/ReDoc pages load their own CDN assets; the
    # policy above is for our page, so those two paths are exempt
    # rather than silently broken. Everything else gets the CSP.
    if request.url.path not in ("/docs", "/redoc"):
        csp = _CONTENT_SECURITY_POLICY
        # Issue #114: client-side OCR (Tesseract.js) compiles a
        # WebAssembly core in a same-origin worker. That needs
        # 'wasm-unsafe-eval' — scoped to the PDF loves me page and
        # the vendored Tesseract assets only, nowhere else on the
        # site. It does not allow eval() of JavaScript strings.
        if request.url.path == "/pdf-loves-me" or request.url.path.startswith(
            "/static/vendor/tesseract/"
        ):
            csp = csp.replace(
                "script-src 'self' ", "script-src 'self' 'wasm-unsafe-eval' ", 1
            )
        response.headers["Content-Security-Policy"] = csp
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
    return response

logger = logging.getLogger(__name__)

# Documented size policy (issue #80, README "Ingestion states and
# size policy"): PDF only, at most 25 MB and MAX_PAGES pages; uploads
# over one embedding slice (100 chunks) ingest asynchronously.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB upload limit for the MVP.
MAX_CHUNKS = 10_000  # Bounds embedding quota/work per document (#80).
_UPLOAD_READ_CHUNK = 1024 * 1024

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
    # Issue #94: optional workspace narrowing ("public-demo" or the
    # caller's own private workspace). Anything else is not-found,
    # never a widening.
    workspace_id: str | None = Field(default=None, min_length=1, max_length=64)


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
    # Issue #90: full passage text for the evidence inspector, so a
    # citation click can show the exact chunk with the verified quote
    # highlighted. Bounded by chunking (<=1800 chars) and only ever
    # sent for final hits/citations, never the corpus (#88 bounds).
    passage: str = ""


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
    # Issue #80 ingestion honesty: stored | processing | failed, with
    # a plain-words reason for non-stored rows. Only "stored" rows are
    # searchable/selectable.
    status: str = "stored"
    reason: str | None = None
    pages_with_text: int | None = None
    chunks_total: int | None = None
    # Issue #82: failed but resumable via Retry without re-upload.
    retryable: bool = False
    chunks_done: int | None = None
    workspace_id: str = PUBLIC_WORKSPACE_ID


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
    retryable: bool = False
    retry_count: int = 0


def _job_response(session_factory, job) -> IngestionJobResponse:
    """Job payload with plain-words error and honest retryability:
    Retry is offered only when every chunk is staged in Postgres and
    the retry cap is not exhausted (#82)."""
    staged = store.staged_chunk_count(session_factory, job.version_id)
    embedded = store.embedded_chunk_count(session_factory, job.version_id)
    retryable = (
        job.status != "processing"
        and job.chunks_total > 0
        and job.retry_count < jobs.MAX_JOB_RETRIES
        and staged == job.chunks_total
        and embedded < job.chunks_total
    )
    return IngestionJobResponse(
        document_id=job.document_id,
        version_id=job.version_id,
        filename=job.filename,
        status=job.status,
        chunks_done=job.chunks_done,
        chunks_total=job.chunks_total,
        error=jobs.plain_job_error(job.status, job.error, retryable=retryable),
        created_at=job.created_at,
        updated_at=job.updated_at,
        retryable=retryable,
        retry_count=job.retry_count,
    )


def _processing_upload_response(
    document_id, version_id, filename, pages, pages_with_text, chunks
) -> JSONResponse:
    return JSONResponse(
        status_code=202,
        content={
            "status": "processing",
            "state": "processing",
            "document_id": document_id,
            "version_id": version_id,
            "filename": filename,
            "pages": pages,
            "pages_with_text": pages_with_text,
            "chunks": chunks,
        },
    )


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


@app.get("/privacy")
def privacy() -> FileResponse:
    """Public privacy policy (issue #104), served on the app domain
    so Google consent-screen publishing has a privacy-policy URL.
    Static plain-language page consistent with
    docs/PRIVACY_AND_RETENTION.md; no data, no auth, same CSP."""
    return FileResponse(STATIC_DIR / "privacy.html", media_type="text/html")


@app.get("/pdf-loves-me")
def pdf_loves_me() -> FileResponse:
    """PDF loves me tools (issues #108/#110/#112): organize, edit,
    sign, redact, forms, compare, extract, metadata, scan, copy, and
    OCR tools run in the browser with vendored pdf-lib/PDF.js/
    Tesseract.js and never reach this server. The secure/optimize
    and Office/HTML conversion tools call the in-memory endpoints
    below and are labelled as uploading in the UI and on /privacy."""
    return FileResponse(STATIC_DIR / "pdf-loves-me.html", media_type="text/html")


# --- PDF loves me server tools (issue #112) -----------------------
# In-memory only: the file and any password live for one request,
# are never stored, and are never logged. Observability is the same
# allowlist style as #92: tool name, status, byte/page counts, ms.
# No filename, password, URL, or document text in logs.


# At most two tool jobs at once: pikepdf/Pillow work is CPU/memory
# heavy and the free tier is one small process (issue #112 review).
_PDF_TOOL_SEMAPHORE = threading.BoundedSemaphore(2)


def _pdf_tool_response(
    tool: str,
    result: pdf_tools_server.ToolResult,
    *,
    download_name: str,
    started: float,
    input_bytes: int,
    media_type: str = "application/pdf",
) -> Response:
    import json as _json

    logger.info(
        "pdf_tool_observability %s",
        _json.dumps(
            {
                "event": "pdf_tool",
                "tool": tool,
                "status_code": 200,
                "input_bytes": input_bytes,
                "output_bytes": len(result.data),
                "pages": result.pages,
                "total_ms": round((time.perf_counter() - started) * 1000, 1),
            },
            sort_keys=True,
        ),
    )
    # Header safety (review P2): ASCII fallback filename plus
    # RFC 5987 filename* for non-Latin names; notes stripped of
    # control characters before they reach a header.
    from urllib.parse import quote as _quote

    ascii_name = download_name.encode("ascii", "ignore").decode("ascii")
    ascii_name = "".join(
        c if c.isalnum() or c in "-_. " else "-" for c in ascii_name
    ).strip(" .-") or "converted"
    if "." in download_name and "." not in ascii_name:
        ascii_name += "." + download_name.rsplit(".", 1)[-1]
    clean_note = "".join(
        c for c in result.note if c >= " " and c != "\x7f")
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{_quote(download_name)}"
        ),
        "Cache-Control": "no-store",
        "X-GT-Pages": str(result.pages),
        "X-GT-Note": clean_note.encode("ascii", "replace").decode("ascii")[:500],
    }
    for key, value in result.extra.items():
        headers["X-GT-" + key.replace("_", "-").title()] = (
            str(value).encode("ascii", "replace").decode("ascii")[:200]
        )
    return Response(
        content=result.data, media_type=media_type, headers=headers
    )


def _pdf_tool_error(tool: str, exc: pdf_tools_server.ToolError, started: float) -> JSONResponse:
    import json as _json

    logger.info(
        "pdf_tool_observability %s",
        _json.dumps(
            {
                "event": "pdf_tool",
                "tool": tool,
                "status_code": exc.status,
                "total_ms": round((time.perf_counter() - started) * 1000, 1),
            },
            sort_keys=True,
        ),
    )
    return JSONResponse(
        status_code=exc.status,
        content={"detail": exc.message},
        headers={"Cache-Control": "no-store"},
    )


async def _parse_tool_form(request: Request) -> tuple[dict[str, str], bytes, str]:
    """Parse the multipart form IN MEMORY (issue #112 review):
    Starlette's UploadFile spools to disk past ~1 MB, which would
    break the in-memory promise. The middleware already capped and
    buffered the body; here it is parsed with python-multipart
    callbacks and never touches disk. Returns (fields, file_bytes,
    filename)."""
    from multipart import MultipartParser
    from multipart.multipart import parse_options_header

    content_type = request.headers.get("content-type", "")
    _media, params = parse_options_header(content_type)
    boundary = params.get(b"boundary") or params.get("boundary")
    if isinstance(boundary, str):
        boundary = boundary.encode()
    if not boundary:
        raise pdf_tools_server.ToolError("That upload could not be understood.", 400)
    body = await request.body()
    fields: dict[str, str] = {}
    file_bytes = b""
    filename = "document.pdf"
    current: dict = {}

    def on_part_begin():
        current.clear()
        current["headers"] = {}
        current["data"] = bytearray()

    def on_header_field(data, start, end):
        current["hf"] = current.get("hf", b"") + data[start:end]

    def on_header_value(data, start, end):
        current["hv"] = current.get("hv", b"") + data[start:end]

    def on_header_end():
        name = current.pop("hf", b"").decode("latin1").lower()
        current["headers"][name] = current.pop("hv", b"").decode("latin1")

    def on_part_data(data, start, end):
        current["data"] += data[start:end]
        if len(current["data"]) > MAX_UPLOAD_BYTES + 1024:
            raise pdf_tools_server.ToolError(
                "This file is larger than the 25 MB server-tool limit.", 413
            )

    def on_part_end():
        nonlocal file_bytes, filename
        disposition = current["headers"].get("content-disposition", "")
        _disp, disp_params = parse_options_header(disposition)
        name = disp_params.get(b"name") or disp_params.get("name") or b""
        if isinstance(name, bytes):
            name = name.decode("latin1")
        raw_filename = disp_params.get(b"filename") or disp_params.get("filename")
        if name == "file":
            file_bytes = bytes(current["data"])
            if raw_filename:
                filename = (
                    raw_filename.decode("utf-8", "replace")
                    if isinstance(raw_filename, bytes)
                    else str(raw_filename)
                )
        elif name:
            fields[name] = bytes(current["data"]).decode("utf-8", "replace")[:512]

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )
    try:
        parser.write(body)
        parser.finalize()
    except pdf_tools_server.ToolError:
        raise
    except Exception:
        raise pdf_tools_server.ToolError(
            "That upload could not be understood.", 400
        ) from None
    if not file_bytes:
        raise pdf_tools_server.ToolError("Choose a file first.", 400)
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise pdf_tools_server.ToolError(
            "This file is larger than the 25 MB server-tool limit.", 413
        )
    return fields, file_bytes, filename


def _tool_download_name(original: str | None, suffix: str,
                        extension: str = ".pdf") -> str:
    stem = Path(original or "document.pdf").stem
    stem = "".join(c if c.isalnum() or c in "-_ " else "-" for c in stem).strip()
    return f"{(stem or 'document')[:80]}-{suffix}{extension}"


async def _run_pdf_tool(tool: str, request: Request, operation, suffix: str,
                        extension: str = ".pdf",
                        media_type: str = "application/pdf"):
    """Shared endpoint body: parse in memory, bound concurrency,
    map every failure to a plain-words ToolError (never a bare 500
    with a traceback that could carry user data)."""
    started = time.perf_counter()
    if not _PDF_TOOL_SEMAPHORE.acquire(blocking=False):
        return _pdf_tool_error(
            tool,
            pdf_tools_server.ToolError(
                "The PDF tools are busy right now. Wait a few seconds and try again.",
                429,
            ),
            started,
        )
    try:
        fields, data, filename = await _parse_tool_form(request)
        result = await run_in_threadpool(operation, data, fields)
    except pdf_tools_server.ToolError as exc:
        return _pdf_tool_error(tool, exc, started)
    except Exception:
        return _pdf_tool_error(
            tool,
            pdf_tools_server.ToolError(
                "GroundTruth could not finish this tool run. Nothing was "
                "stored; check the file and try again.",
                500,
            ),
            started,
        )
    finally:
        _PDF_TOOL_SEMAPHORE.release()
    return _pdf_tool_response(
        tool,
        result,
        download_name=_tool_download_name(filename, suffix, extension),
        started=started,
        input_bytes=len(data),
        media_type=media_type,
    )


def _bool_field(fields: dict[str, str], name: str, default: bool) -> bool:
    value = fields.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("true", "1", "yes", "on")


@app.post("/api/v1/pdf-tools/protect")
async def pdf_tool_protect(request: Request):
    return await _run_pdf_tool(
        "protect",
        request,
        lambda data, f: pdf_tools_server.protect_pdf(
            data,
            password=f.get("password", ""),
            current_password=f.get("current_password", ""),
            allow_print=_bool_field(f, "allow_print", True),
            allow_copy=_bool_field(f, "allow_copy", True),
        ),
        "protected",
    )


@app.post("/api/v1/pdf-tools/unlock")
async def pdf_tool_unlock(request: Request):
    return await _run_pdf_tool(
        "unlock",
        request,
        lambda data, f: pdf_tools_server.unlock_pdf(
            data, password=f.get("password", "")
        ),
        "unlocked",
    )


@app.post("/api/v1/pdf-tools/compress")
async def pdf_tool_compress(request: Request):
    return await _run_pdf_tool(
        "compress",
        request,
        lambda data, f: pdf_tools_server.compress_pdf(
            data, level=f.get("level", "balanced"), password=f.get("password", "")
        ),
        "compressed",
    )


@app.post("/api/v1/pdf-tools/repair")
async def pdf_tool_repair(request: Request):
    return await _run_pdf_tool(
        "repair",
        request,
        lambda data, f: pdf_tools_server.repair_pdf(
            data, password=f.get("password", "")
        ),
        "repaired",
    )


@app.post("/api/v1/pdf-tools/pdfa-style")
async def pdf_tool_pdfa_style(request: Request):
    # No filename-derived title: the user's filename must not leak
    # into document metadata they may share (issue #112 review).
    return await _run_pdf_tool(
        "pdfa-style",
        request,
        lambda data, f: pdf_tools_server.pdfa_style_pdf(
            data, password=f.get("password", "")
        ),
        "pdfa-style",
    )


class WebToPdfRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


@app.post("/api/v1/pdf-tools/web-to-pdf")
async def pdf_tool_web_to_pdf(request: Request, payload: WebToPdfRequest):
    started = time.perf_counter()
    if not _PDF_TOOL_SEMAPHORE.acquire(blocking=False):
        return _pdf_tool_error(
            "web-to-pdf",
            pdf_tools_server.ToolError(
                "The PDF tools are busy right now. Wait a few seconds and try again.",
                429,
            ),
            started,
        )
    try:
        result = await run_in_threadpool(pdf_tools_server.web_to_pdf, payload.url)
    except pdf_tools_server.ToolError as exc:
        return _pdf_tool_error("web-to-pdf", exc, started)
    except Exception:
        return _pdf_tool_error(
            "web-to-pdf",
            pdf_tools_server.ToolError(
                "GroundTruth could not finish this tool run. Nothing was "
                "stored; check the address and try again.",
                500,
            ),
            started,
        )
    finally:
        _PDF_TOOL_SEMAPHORE.release()
    return _pdf_tool_response(
        "web-to-pdf",
        result,
        download_name="web-page.pdf",
        started=started,
        input_bytes=0,
    )


# --- PDF loves me Office/HTML tools (issue #114) ------------------
# Same in-memory contract as the 8c tools. Office files are
# preflighted (zip/XML/macro guards) in pdf_office before parsing.
# OCR itself runs in the browser; the ocr-to-* endpoints receive
# only the extracted text the browser sends, never the scanned PDF.

_DOCX_MEDIA = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
_XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX_MEDIA = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
)


@app.post("/api/v1/pdf-tools/word-to-pdf")
async def pdf_tool_word_to_pdf(request: Request):
    return await _run_pdf_tool(
        "word-to-pdf", request, lambda data, f: pdf_office.docx_to_pdf(data),
        "converted",
    )


@app.post("/api/v1/pdf-tools/excel-to-pdf")
async def pdf_tool_excel_to_pdf(request: Request):
    return await _run_pdf_tool(
        "excel-to-pdf", request, lambda data, f: pdf_office.xlsx_to_pdf(data),
        "converted",
    )


@app.post("/api/v1/pdf-tools/powerpoint-to-pdf")
async def pdf_tool_powerpoint_to_pdf(request: Request):
    return await _run_pdf_tool(
        "powerpoint-to-pdf", request,
        lambda data, f: pdf_office.pptx_to_pdf(data), "converted",
    )


@app.post("/api/v1/pdf-tools/office-to-pdf")
async def pdf_tool_office_to_pdf(request: Request):
    return await _run_pdf_tool(
        "office-to-pdf", request, lambda data, f: pdf_office.office_to_pdf(data),
        "converted",
    )


@app.post("/api/v1/pdf-tools/pdf-to-word")
async def pdf_tool_pdf_to_word(request: Request):
    return await _run_pdf_tool(
        "pdf-to-word", request,
        lambda data, f: pdf_office.pdf_to_docx(data, f.get("password", "")),
        "converted", extension=".docx", media_type=_DOCX_MEDIA,
    )


@app.post("/api/v1/pdf-tools/pdf-to-excel")
async def pdf_tool_pdf_to_excel(request: Request):
    return await _run_pdf_tool(
        "pdf-to-excel", request,
        lambda data, f: pdf_office.pdf_to_xlsx(data, f.get("password", "")),
        "converted", extension=".xlsx", media_type=_XLSX_MEDIA,
    )


@app.post("/api/v1/pdf-tools/pdf-to-powerpoint")
async def pdf_tool_pdf_to_powerpoint(request: Request):
    return await _run_pdf_tool(
        "pdf-to-powerpoint", request,
        lambda data, f: pdf_office.pdf_to_pptx(data, f.get("password", "")),
        "converted", extension=".pptx", media_type=_PPTX_MEDIA,
    )


class HtmlToPdfRequest(BaseModel):
    html: str = Field(min_length=1, max_length=2 * 1024 * 1024)


@app.post("/api/v1/pdf-tools/html-to-pdf")
async def pdf_tool_html_to_pdf(request: Request):
    """Paste (JSON {html}) or upload (.html file). Scripts never run,
    nothing external is fetched — see pdf_office.html_to_pdf."""
    started = time.perf_counter()
    if not _PDF_TOOL_SEMAPHORE.acquire(blocking=False):
        return _pdf_tool_error(
            "html-to-pdf",
            pdf_tools_server.ToolError(
                "The PDF tools are busy right now. Wait a few seconds and try again.",
                429,
            ),
            started,
        )
    try:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            payload = HtmlToPdfRequest.model_validate(await request.json())
            html = payload.html
            input_bytes = len(html.encode("utf-8", "replace"))
            download_name = "html-document.pdf"
        else:
            _fields, data, filename = await _parse_tool_form(request)
            if len(data) > pdf_office.MAX_HTML_BYTES:
                raise pdf_tools_server.ToolError(
                    "That HTML file is larger than the 2 MB limit.", 413)
            html = data.decode("utf-8", "replace")
            input_bytes = len(data)
            download_name = _tool_download_name(filename, "converted")
        result = await run_in_threadpool(pdf_office.html_to_pdf, html)
    except pdf_tools_server.ToolError as exc:
        return _pdf_tool_error("html-to-pdf", exc, started)
    except Exception:
        return _pdf_tool_error(
            "html-to-pdf",
            pdf_tools_server.ToolError(
                "GroundTruth could not finish this tool run. Nothing was "
                "stored; check the HTML and try again.", 400),
            started,
        )
    finally:
        _PDF_TOOL_SEMAPHORE.release()
    return _pdf_tool_response(
        "html-to-pdf", result, download_name=download_name,
        started=started, input_bytes=input_bytes,
    )


class OcrTextRequest(BaseModel):
    """Text the browser extracted with OCR. The scanned PDF itself
    never uploads; only these lines do, in memory, not stored."""

    pages: list[Annotated[
        list[Annotated[str, Field(max_length=2000)]],
        Field(max_length=500),
    ]] = Field(min_length=1, max_length=30)
    filename: str = Field(default="document.pdf", max_length=200)


def _validate_ocr_pages(payload: OcrTextRequest) -> list[list[str]]:
    total_chars = 0
    for page in payload.pages:
        if len(page) > 500:
            raise pdf_tools_server.ToolError(
                "OCR produced too many lines on one page to convert.", 413)
        total_chars += sum(len(line) for line in page)
    if total_chars > 500_000:
        raise pdf_tools_server.ToolError(
            "OCR produced more text than the converter handles at once. "
            "Convert fewer pages at a time.", 413)
    return payload.pages


async def _run_ocr_text_tool(tool: str, request: Request,
                             payload: OcrTextRequest, operation,
                             extension: str, media_type: str):
    started = time.perf_counter()
    if not _PDF_TOOL_SEMAPHORE.acquire(blocking=False):
        return _pdf_tool_error(
            tool,
            pdf_tools_server.ToolError(
                "The PDF tools are busy right now. Wait a few seconds and try again.",
                429,
            ),
            started,
        )
    try:
        pages = _validate_ocr_pages(payload)
        result = await run_in_threadpool(
            operation, b"", "", pages)
    except pdf_tools_server.ToolError as exc:
        return _pdf_tool_error(tool, exc, started)
    except Exception:
        return _pdf_tool_error(
            tool,
            pdf_tools_server.ToolError(
                "GroundTruth could not finish this tool run. Nothing was "
                "stored; try again.", 500),
            started,
        )
    finally:
        _PDF_TOOL_SEMAPHORE.release()
    return _pdf_tool_response(
        tool, result,
        download_name=_tool_download_name(payload.filename, "ocr", extension),
        started=started, input_bytes=0, media_type=media_type,
    )


@app.post("/api/v1/pdf-tools/ocr-to-word")
async def pdf_tool_ocr_to_word(request: Request, payload: OcrTextRequest):
    return await _run_ocr_text_tool(
        "ocr-to-word", request, payload, pdf_office.pdf_to_docx,
        ".docx", _DOCX_MEDIA)


@app.post("/api/v1/pdf-tools/ocr-to-excel")
async def pdf_tool_ocr_to_excel(request: Request, payload: OcrTextRequest):
    return await _run_ocr_text_tool(
        "ocr-to-excel", request, payload, pdf_office.pdf_to_xlsx,
        ".xlsx", _XLSX_MEDIA)


# --- PDF loves me AI tools (issue #116) ---------------------------
# The browser extracts page-tagged text; only that text is sent to
# GroundTruth and on to Gemini (free tier). It is not stored and
# never logged — observability carries counts only. The middleware
# above already origin-checks, rate-limits, and body-caps every
# /api/v1/pdf-tools/ POST; AI runs get a tighter quota budget too.

class AiPageText(BaseModel):
    page: int = Field(ge=1, le=100_000)
    text: str = Field(max_length=pdf_ai.MAX_PAGE_CHARS)


class AiSummarizeRequest(BaseModel):
    pages: list[AiPageText] = Field(min_length=1, max_length=pdf_ai.MAX_PAGES)
    length: str = Field(default="medium", max_length=20)
    language: str = Field(default="en", max_length=10)


class AiTranslateRequest(BaseModel):
    pages: list[AiPageText] = Field(min_length=1, max_length=pdf_ai.MAX_PAGES)
    language: str = Field(default="hi", max_length=10)


# AI runs get their own single slot: a slow Gemini call must not
# block the CPU PDF tools behind the shared semaphore.
_AI_TOOL_SEMAPHORE = threading.BoundedSemaphore(1)


async def _run_ai_tool(tool: str, request: Request, operation):
    started = time.perf_counter()
    if not _AI_TOOL_SEMAPHORE.acquire(blocking=False):
        return _pdf_tool_error(tool, pdf_tools_server.ToolError(
            "An AI run is already in progress. Wait a few seconds and try again.",
            429), started)
    headers = request.headers
    key = pdf_tools_server.caller_rate_key(
        headers.get("x-forwarded-for"), request.client.host if request.client else None)
    if not check_ai_tool_rate(key) or not check_ai_global_rate():
        _AI_TOOL_SEMAPHORE.release()
        return _pdf_tool_error(tool, pdf_tools_server.ToolError(
            "Too many AI runs in a short time — the free AI quota is "
            "shared. Wait a minute and try again.", 429), started)
    try:
        result = await run_in_threadpool(operation)
    except pdf_tools_server.ToolError as exc:
        return _pdf_tool_error(tool, exc, started)
    except Exception:
        return _pdf_tool_error(tool, pdf_tools_server.ToolError(
            "GroundTruth could not finish this AI run. Nothing was "
            "stored; try again in a minute.", 500), started)
    finally:
        _AI_TOOL_SEMAPHORE.release()
    logger.info("pdf_tool_observability %s", json.dumps({
        "event": "pdf_tool", "tool": tool, "status_code": 200,
        "pages": result.get("pages_used", 0),
        "input_chars": result.get("chars_used", 0),
        "total_ms": round((time.perf_counter() - started) * 1000, 1),
    }, sort_keys=True))
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/pdf-tools/ai-summarize")
async def pdf_tool_ai_summarize(
    request: Request,
    payload: AiSummarizeRequest,
    generation_provider: Annotated[
        GenerationProvider | None, Depends(get_generation_provider)],
):
    return await _run_ai_tool("ai-summarize", request, lambda: pdf_ai.summarize(
        generation_provider,
        [p.model_dump() for p in payload.pages],
        payload.length, payload.language))


@app.post("/api/v1/pdf-tools/ai-translate")
async def pdf_tool_ai_translate(
    request: Request,
    payload: AiTranslateRequest,
    generation_provider: Annotated[
        GenerationProvider | None, Depends(get_generation_provider)],
):
    return await _run_ai_tool("ai-translate", request, lambda: pdf_ai.translate(
        generation_provider,
        [p.model_dump() for p in payload.pages],
        payload.language))


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(OperationalError)
@app.exception_handler(InterfaceError)
@app.exception_handler(PoolTimeoutError)
async def _store_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """Issue #86: a connection-level evidence-store failure is a
    temporary outage, not a server bug — answer an honest 503 with a
    plain message instead of a bare 500. Only the exception class is
    logged: driver messages can carry connection details. Programming
    errors (integrity, data, ...) are deliberately not caught here."""
    logger.error(
        "Evidence store unavailable on %s %s: %s",
        request.method,
        request.url.path,
        type(exc).__name__,
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": (
                "The document store is temporarily unavailable. "
                "Please try again in a few minutes."
            )
        },
    )


@app.get("/ready")
def ready(
    session_factory: Annotated[Any, Depends(get_session_factory)],
) -> dict[str, str]:
    """Readiness means the evidence store actually answers (issue
    #86): checking only that DATABASE_URL is set reported ready
    while every DB-backed endpoint was failing."""
    if session_factory is None:
        raise HTTPException(status_code=503, detail="Evidence store is not configured.")
    session = session_factory()
    try:
        session.execute(sql_text("SELECT 1"))
    finally:
        session.close()
    return {"status": "ready"}


def get_identity_verifier():
    """Configured OIDC verifier or None (demo-only mode). Tests
    override with a local double; production reads env config."""
    return configured_verifier()


def get_principal(
    request: Request,
    verifier: Annotated[Any, Depends(get_identity_verifier)],
) -> Principal:
    """Resolve the caller. No token = anonymous demo access. A
    presented token that cannot verify is a 401, never a silent
    downgrade to anonymous (different data visibility)."""
    header = request.headers.get("authorization", "")
    if not header:
        return ANONYMOUS
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Invalid sign-in token.")
    if verifier is None:
        if auth_misconfigured():
            raise HTTPException(
                status_code=503,
                detail="Sign-in is misconfigured on this deployment.",
            )
        raise HTTPException(
            status_code=401, detail="Sign-in is not configured on this deployment."
        )
    try:
        return verifier.verify(token.strip())
    except AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


PrincipalDep = Annotated[Principal, Depends(get_principal)]
SessionFactoryDep = Annotated[Any, Depends(get_session_factory)]
EmbeddingProviderDep = Annotated[EmbeddingProvider | None, Depends(get_embedding_provider)]
GenerationProviderDep = Annotated[GenerationProvider | None, Depends(get_generation_provider)]

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _readable_workspaces(
    principal: Principal, requested: str | None = None
) -> tuple[str, ...]:
    """Readable workspaces, optionally narrowed to one requested
    workspace. Requesting a workspace the caller cannot read is
    not-found — same shape as a workspace that does not exist."""
    readable = principal.readable_workspace_ids
    if requested is None:
        return readable
    if requested not in readable:
        raise HTTPException(status_code=404, detail="Unknown workspace.")
    return (requested,)


def _write_workspace(principal: Principal, verifier) -> str:
    """Where an upload lands. Signed-in: own private workspace.
    Anonymous: public demo only while sign-in is unconfigured
    (legacy demo); once configured, demo is read-only."""
    if principal.authenticated:
        assert principal.workspace_id is not None
        return principal.workspace_id
    if verifier is not None or auth_misconfigured():
        # Misconfigured auth fails closed: demo read-only, never
        # silently world-writable (review B2).
        raise HTTPException(
            status_code=401,
            detail="Sign in to upload documents to your private workspace.",
        )
    return PUBLIC_WORKSPACE_ID


def _enforce_write_rate(request: Request, principal: Principal) -> None:
    key = principal.workspace_id or (
        request.client.host if request.client else "unknown"
    )
    if not check_write_rate(key):
        raise HTTPException(
            status_code=429,
            detail="Too many write requests — please wait a minute and try again.",
        )


@app.get("/api/v1/workspaces")
def workspaces(
    principal: PrincipalDep,
    verifier: Annotated[Any, Depends(get_identity_verifier)],
) -> dict[str, Any]:
    """Workspace/auth state for the UI. Honest affordances only:
    ``auth_configured`` tells the UI whether sign-in exists at all;
    ``sign_in`` carries the public browser sign-in config (provider,
    issuer, client id — public identifiers, never a secret) only
    when a Google issuer is fully configured AND a verifier will
    actually check the resulting token (issue #102). No fake login
    is offered when it does not."""
    items = [
        {
            "workspace_id": PUBLIC_WORKSPACE_ID,
            "label": "Public demo",
            "kind": "public",
            "writable": verifier is None and not auth_misconfigured(),
        }
    ]
    if principal.authenticated:
        items.append(
            {
                "workspace_id": principal.workspace_id,
                "label": "Private workspace",
                "kind": "private",
                "writable": True,
            }
        )
    return {
        "auth_configured": verifier is not None or auth_misconfigured(),
        "auth_misconfigured": auth_misconfigured(),
        "authenticated": principal.authenticated,
        "sign_in": public_sign_in_config() if verifier is not None else None,
        "workspaces": items,
    }


@app.get("/api/v1/documents", response_model=list[DocumentListItem])
def list_documents(
    session_factory: SessionFactoryDep, principal: PrincipalDep
) -> list[DocumentListItem]:
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    jobs.reap_stale_processing_jobs(session_factory)
    return [
        DocumentListItem(
            document_id=summary.document_id,
            title=summary.title,
            filename=summary.filename,
            pages=summary.pages,
            chunk_count=summary.chunk_count,
            created_at=summary.created_at,
            status=summary.status,
            reason=summary.reason,
            pages_with_text=summary.pages_with_text,
            chunks_total=summary.chunks_total,
            retryable=summary.retryable,
            chunks_done=summary.chunks_done,
            workspace_id=summary.workspace_id,
        )
        for summary in store.list_documents(
            session_factory, principal.readable_workspace_ids
        )
    ]


def _upload_rejection(
    status_code: int,
    state: str,
    reason: str,
    filename: str,
    **extra: Any,
) -> JSONResponse:
    """Explicit ingestion state for a known-bad upload (issue #80).

    ``state`` is stable/machine-readable, ``reason`` is plain words
    safe to show verbatim (never parser/provider internals), and
    ``detail`` mirrors ``reason`` for clients that only read the
    FastAPI error field. Rejected files are not persisted: there is
    no junk row to clean up, and the state is reported synchronously
    to the uploader instead of silently vanishing.
    """
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "rejected",
            "state": state,
            "reason": reason,
            "detail": reason,
            "filename": filename,
            **extra,
        },
    )


@app.post("/api/v1/documents")
async def ingest_document(
    file: UploadFile,
    background_tasks: BackgroundTasks,
    session_factory: SessionFactoryDep,
    embedding_provider: EmbeddingProviderDep,
    principal: PrincipalDep,
    request: Request,
    verifier: Annotated[Any, Depends(get_identity_verifier)],
):
    # String(500) columns: a huge filename must not 500 on Postgres.
    # Issue #94: resolve destination workspace first — a
    # read-only-demo refusal must not depend on file contents.
    workspace_id = _write_workspace(principal, verifier)
    _enforce_write_rate(request, principal)
    if workspace_id != PUBLIC_WORKSPACE_ID and session_factory is not None:
        try:
            doc_cap = max(
                1, int(os.getenv("GT_PRIVATE_WORKSPACE_MAX_DOCUMENTS", "200"))
            )
        except ValueError:
            doc_cap = 200
        if store.workspace_document_count(session_factory, workspace_id) >= doc_cap:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Your private workspace has reached its document "
                    "limit — delete a document to add another."
                ),
            )
    filename = (file.filename or "document.pdf")[:500]
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in {
        "application/pdf",
        "application/x-pdf",
        "application/octet-stream",
    }:
        return _upload_rejection(
            415,
            "unsupported_type",
            "Only PDF uploads are supported. Convert the file to PDF and try again.",
            filename,
        )
    # Read with the size cap enforced as bytes arrive, bounding
    # handler memory (declared-oversized bodies are rejected earlier
    # by _UploadSizeLimitMiddleware, before multipart spooling).
    chunks: list[bytes] = []
    received = 0
    while True:
        chunk = await file.read(_UPLOAD_READ_CHUNK)
        if not chunk:
            break
        received += len(chunk)
        if received > MAX_UPLOAD_BYTES:
            return _upload_rejection(
                413,
                "file_too_large",
                "This file is larger than the 25 MB upload limit. "
                "Split it into smaller PDFs and upload those instead.",
                filename,
            )
        chunks.append(chunk)
    payload = b"".join(chunks)
    if not payload:
        return _upload_rejection(
            400,
            "empty_file",
            "The uploaded file is empty (0 bytes). Choose a PDF with content.",
            filename,
        )
    # The PDF header may follow a short prefix; the spec allows it
    # within the first 1024 bytes. No header = not a PDF at all,
    # which is a different honest state from a damaged PDF.
    if b"%PDF-" not in payload[:1024]:
        return _upload_rejection(
            415,
            "not_a_pdf",
            "This file is not a PDF, whatever its name says. "
            "Upload a real PDF document.",
            filename,
        )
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

    try:
        parsed = PdfLoader().load_bytes(payload, filename=filename)
    except EncryptedPdfError:
        return _upload_rejection(
            422,
            "encrypted_pdf",
            "This PDF is password-protected, so its text cannot be read. "
            "Remove the password and upload it again.",
            filename,
        )
    except TooManyPagesError as exc:
        return _upload_rejection(
            413,
            "too_many_pages",
            f"This PDF has {exc.page_count} pages, over the {exc.limit}-page "
            "limit. Split it into smaller PDFs and upload those instead.",
            filename,
            pages=exc.page_count,
        )
    except Exception:
        # Parser internals stay in the server log; the uploader gets
        # a plain-words state, not a pypdf exception string (#80).
        logger.exception("Could not parse uploaded PDF")
        return _upload_rejection(
            422,
            "malformed_pdf",
            "This PDF could not be read — it may be damaged or incomplete. "
            "Try re-exporting it, then upload again. Nothing was stored.",
            filename,
        )

    # Ids are content-addressed (hash of the extracted text) so
    # re-uploading the same document — even re-exported to different
    # bytes — is a deterministic duplicate, never a second copy.
    # Private ids are namespaced by workspace: same content in the
    # demo or another workspace gets a different id, so duplicate
    # detection/job lookup can never reveal or collide with another
    # workspace's copy (issue #94). Public ids keep legacy form.
    if workspace_id == PUBLIC_WORKSPACE_ID:
        document_id = parsed.content_hash[:32]
    else:
        document_id = hashlib.sha256(
            f"{workspace_id}\x00{parsed.content_hash}".encode()
        ).hexdigest()[:32]
    version_id = f"{document_id}:v1"
    version = StructureAwareChunker().chunk(parsed, version_id)
    if len(version.chunks) > MAX_CHUNKS:
        return _upload_rejection(
            413,
            "too_many_chunks",
            f"This PDF produces {len(version.chunks)} passages, over the "
            f"{MAX_CHUNKS}-passage limit. Split it into smaller PDFs "
            "and upload those instead.",
            filename,
            pages=parsed.page_count,
            pages_with_text=parsed.text_page_count,
        )
    if not version.chunks:
        if parsed.page_count == 0:
            return _upload_rejection(
                422,
                "no_extractable_text",
                "This PDF has no pages, so there is no text to store.",
                filename,
                pages=0,
                pages_with_text=0,
            )
        if parsed.text_page_count == 0:
            # Scanned/image-only PDFs land here. OCR is deferred by
            # decision (see ingestion/pdf.py); say so plainly.
            return _upload_rejection(
                422,
                "no_extractable_text",
                f"No extractable text was found in this PDF "
                f"({parsed.page_count} "
                f"{'page' if parsed.page_count == 1 else 'pages'}). "
                "Scanned or image-only PDFs cannot be searched yet — "
                "OCR is not enabled. Nothing was stored.",
                filename,
                pages=parsed.page_count,
                pages_with_text=0,
            )
        return _upload_rejection(
            422,
            "no_searchable_text",
            "Text was found in this PDF, but none of it could be stored "
            "as searchable passages (for example, a document of headings "
            "only). Nothing was stored.",
            filename,
            pages=parsed.page_count,
            pages_with_text=parsed.text_page_count,
        )

    document = Document(
        document_id=document_id,
        title=parsed.title,
        source_type="pdf",
        source_uri=parsed.source_uri,
        created_at=datetime.now(UTC),
        metadata={
            "filename": filename,
            "pages": parsed.page_count,
            "pages_with_text": parsed.text_page_count,
        },
        versions=(version,),
        workspace_id=workspace_id,
    )
    # A job row, when one exists, is the authority on this content's
    # state — it is checked BEFORE the version rows, because a
    # partially ingested document already has version rows committed
    # (slice 0) and must not be reported as a stored duplicate.
    jobs.reap_stale_processing_jobs(session_factory)
    job = jobs.get_ingestion_job(session_factory, document_id)
    if job is not None and job.workspace_id != workspace_id:
        raise HTTPException(status_code=404, detail="Unknown document.")
    attempt_token: str | None = None
    if job is not None and job.status == "processing":
        return _processing_upload_response(
            document_id,
            version_id,
            filename,
            parsed.page_count,
            parsed.text_page_count,
            len(version.chunks),
        )
    # A failed job means the content is ingestible again. Since #82
    # staged chunks and completed embedding slices are kept, so the
    # re-upload resumes only the missing slices; the document stays
    # out of retrieval until the job succeeds, so a partial document
    # still cannot masquerade as a stored duplicate (#80). The claim
    # is atomic: concurrent re-uploads / a racing Retry produce
    # exactly one worker.
    reset_job = job is not None and job.status != "succeeded"
    if reset_job:
        claimed_job, outcome = jobs.claim_reupload(
            session_factory,
            document_id,
            filename=filename,
            chunks_total=len(version.chunks),
            chunks_done=store.embedded_chunk_count(session_factory, version_id),
        )
        if outcome != "claimed" or claimed_job is None:
            return _processing_upload_response(
                document_id,
                version_id,
                filename,
                parsed.page_count,
                parsed.text_page_count,
                len(version.chunks),
            )
        attempt_token = claimed_job.attempt_token
    if not reset_job:
        already = store.find_stored_version(
            session_factory, parsed.content_hash, workspace_id
        )
        if already is not None and (
            already.chunk_count != len(version.chunks)
            or store.embedded_chunk_count(session_factory, already.version_id)
            < already.chunk_count
        ):
            # Staged rows exist but are incomplete (chunk-count drift
            # or missing embeddings, e.g. a succeeded job whose
            # embeddings were lost): never claim stored/duplicate for
            # an unsearchable document — resume it as a job instead,
            # keeping the embeddings that do exist and pruning
            # orphans during staging (#82).
            if job is None:
                created_job, created = jobs.create_ingestion_job(
                    session_factory,
                    document_id=document_id,
                    version_id=version_id,
                    filename=filename,
                    chunks_total=len(version.chunks),
                    workspace_id=workspace_id,
                )
                if created:
                    attempt_token = created_job.attempt_token
                    reset_job = True
            if not reset_job:
                claimed_job, outcome = jobs.claim_reupload(
                    session_factory,
                    document_id,
                    workspace_id=workspace_id,
                    filename=filename,
                    chunks_total=len(version.chunks),
                    chunks_done=store.embedded_chunk_count(
                        session_factory, version_id
                    ),
                )
                if outcome != "claimed" or claimed_job is None:
                    return _processing_upload_response(
                        document_id,
                        version_id,
                        filename,
                        parsed.page_count,
                        parsed.text_page_count,
                        len(version.chunks),
                    )
                attempt_token = claimed_job.attempt_token
                reset_job = True
            already = None
        if already is not None:
            return {
                "status": "stored",
                "state": "duplicate",
                "reason": (
                    "This exact document is already stored; "
                    "nothing was duplicated."
                ),
                "document_id": already.document_id,
                "version_id": already.version_id,
                "filename": filename,
                "pages": parsed.page_count,
                "pages_with_text": parsed.text_page_count,
                "chunks": already.chunk_count,
                "duplicate": True,
                "workspace_id": workspace_id,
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
        if reset_job:
            # Resume synchronously (#82): stage any missing chunks and
            # embed only the missing slice, keeping completed work.
            # persist_document_sliced would mistake staged rows for a
            # stored duplicate even with embeddings missing.
            jobs.run_ingestion_job(
                session_factory,
                embedding_provider,
                document,
                version,
                model_provider=model_provider,
                model_name=model_name,
                attempt_token=attempt_token,
            )
            finished = jobs.get_ingestion_job(session_factory, document_id)
            if finished is None or finished.status != "succeeded":
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "The embedding service failed, so the document was "
                        "not stored. Please try uploading again."
                    ),
                )
            return {
                "status": "stored",
                "state": "stored",
                "document_id": document_id,
                "version_id": version_id,
                "filename": filename,
                "pages": parsed.page_count,
                "pages_with_text": parsed.text_page_count,
                "chunks": len(version.chunks),
                "duplicate": False,
                "workspace_id": workspace_id,
            }
        try:
            stored = store.persist_document_sliced(
                session_factory,
                document,
                version,
                # Small uploads book the same shared quota as
                # background workers (#82): <=100 embeds/60s across
                # ingestion, retries included.
                embed_slice=lambda texts: jobs.embed_with_retry(
                    embedding_provider.embed, texts, jobs.shared_pacer()
                ),
                model_provider=model_provider,
                model_name=model_name,
            )
        except EmbeddingError as exc:
            # Provider internals stay in the server log (#80). A reset
            # job must be marked failed again, or it would sit in
            # "processing" forever with no worker behind it and every
            # retry would be refused as already-processing.
            logger.exception("Embedding failed during upload of")
            if reset_job:
                jobs.update_ingestion_job(
                    session_factory,
                    document_id,
                    status="failed",
                    error=jobs.plain_job_error("failed", str(exc)),
                )
            raise HTTPException(
                status_code=502,
                detail=(
                    "The embedding service failed, so the document was "
                    "not stored. Please try uploading again."
                ),
            ) from exc
        except Exception as exc:
            logger.exception("Storing upload %r failed", filename)
            if reset_job:
                jobs.update_ingestion_job(
                    session_factory,
                    document_id,
                    status="failed",
                    error=jobs.plain_job_error("failed", str(exc)),
                )
            raise HTTPException(
                status_code=500,
                detail=(
                    "The document could not be stored. "
                    "Please try uploading again."
                ),
            ) from exc
        if stored.chunk_count != len(version.chunks):
            if reset_job:
                jobs.update_ingestion_job(
                    session_factory,
                    document_id,
                    status="failed",
                    error=jobs.plain_job_error("failed", "incomplete store"),
                )
            raise HTTPException(
                status_code=500,
                detail=(
                    "The document could not be stored completely. "
                    "Please try uploading again."
                ),
            )
        # Defensive, and a no-op when no job row exists: a failed job
        # was reset above and the content fit in one slice after all,
        # so the document is complete and the job must not stay
        # "processing" and hide it.
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            status="succeeded",
            chunks_done=stored.chunk_count,
            chunks_total=len(version.chunks),
        )
        return {
            "status": "stored",
            "state": "duplicate" if stored.duplicate else "stored",
            "document_id": stored.document_id,
            "version_id": stored.version_id,
            "filename": filename,
            "pages": parsed.page_count,
            "pages_with_text": parsed.text_page_count,
            "chunks": stored.chunk_count,
            "duplicate": stored.duplicate,
            "workspace_id": workspace_id,
        }
    if not reset_job:
        _job, created = jobs.create_ingestion_job(
            session_factory,
            document_id=document_id,
            version_id=version_id,
            filename=filename,
            chunks_total=len(version.chunks),
            workspace_id=workspace_id,
        )
        if created:
            attempt_token = _job.attempt_token
        elif _job.status == "processing":
            # A concurrent upload already owns this job and its
            # worker; scheduling a second worker would double-embed
            # (#80/#82). Report processing and let it finish.
            return _processing_upload_response(
                document_id,
                version_id,
                filename,
                parsed.page_count,
                parsed.text_page_count,
                len(version.chunks),
            )
        else:
            # Succeeded-but-rows-gone, failed-fast owner, or unknown
            # status: claim atomically and ingest for real instead of
            # reporting processing with no worker behind it.
            claimed_job, outcome = jobs.claim_reupload(
                session_factory,
                document_id,
                workspace_id=workspace_id,
                filename=filename,
                chunks_total=len(version.chunks),
                chunks_done=store.embedded_chunk_count(
                    session_factory, version_id
                ),
            )
            if outcome != "claimed" or claimed_job is None:
                return _processing_upload_response(
                    document_id,
                    version_id,
                    filename,
                    parsed.page_count,
                    parsed.text_page_count,
                    len(version.chunks),
                )
            attempt_token = claimed_job.attempt_token
    # Stage every chunk row in Postgres BEFORE the 202 (#82): if the
    # service restarts mid-embedding, Retry can resume from the staged
    # rows without the file. Staging is plain inserts, no embedding
    # quota, and staged chunks stay unsearchable until the job
    # succeeds.
    try:
        store.stage_document_chunks(session_factory, document, version)
    except Exception as exc:
        logger.exception("Staging upload %r failed", filename)
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            only_if_status="processing",
            attempt_token=attempt_token,
            status="failed",
            error=jobs.plain_job_error("failed", str(exc)),
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "The document could not be stored. "
                "Please try uploading again."
            ),
        ) from exc
    try:
        schedule_ingestion(
            background_tasks,
            jobs.run_ingestion_job,
            session_factory,
            embedding_provider,
            document,
            version,
            model_provider=model_provider,
            model_name=model_name,
            attempt_token=attempt_token,
        )
    except Exception as exc:
        # Never leave processing with no worker behind it.
        logger.exception("Scheduling ingestion for %r failed", filename)
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            only_if_status="processing",
            attempt_token=attempt_token,
            status="failed",
            error=jobs.plain_job_error("failed", str(exc)),
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "The document could not be stored. "
                "Please try uploading again."
            ),
        ) from exc
    return _processing_upload_response(
        document_id,
        version_id,
        filename,
        parsed.page_count,
        parsed.text_page_count,
        len(version.chunks),
    )


@app.get(
    "/api/v1/documents/{document_id}/ingestion",
    response_model=IngestionJobResponse,
)
def ingestion_status(
    document_id: str, session_factory: SessionFactoryDep, principal: PrincipalDep
):
    """Report a background ingestion job, or 404 when the document has
    no job row (synchronous ingests never create one)."""
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    jobs.reap_stale_processing_jobs(session_factory)
    job = jobs.get_ingestion_job(session_factory, document_id)
    # Cross-owner = not-found, identical shape (issue #94).
    if job is None or job.workspace_id not in principal.readable_workspace_ids:
        raise HTTPException(
            status_code=404, detail="No ingestion job for this document."
        )
    return _job_response(session_factory, job)


@app.post(
    "/api/v1/documents/{document_id}/ingestion/retry",
    response_model=IngestionJobResponse,
    status_code=202,
)
def retry_ingestion(
    document_id: str,
    background_tasks: BackgroundTasks,
    session_factory: SessionFactoryDep,
    embedding_provider: EmbeddingProviderDep,
    principal: PrincipalDep,
    request: Request,
    verifier: Annotated[Any, Depends(get_identity_verifier)],
):
    """Resume a failed/interrupted ingestion job without re-upload (#82).

    Only a ``failed`` job with every chunk staged in Postgres can
    retry; completed slices keep their embeddings. The public demo
    has no login, so the claim is atomic (concurrent clicks start
    exactly one worker), capped per job, and cooled down between
    attempts — Retry cannot be used as an unbounded quota trigger.
    All refusals are plain words with no internals.
    """
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    if embedding_provider is None:
        raise HTTPException(
            status_code=503,
            detail="Embeddings are not configured: GEMINI_API_KEY is not set.",
        )
    _enforce_write_rate(request, principal)
    jobs.reap_stale_processing_jobs(session_factory)
    job = jobs.get_ingestion_job(session_factory, document_id)
    # Retry is a write: only the owning workspace may trigger it
    # (public demo only in legacy unconfigured mode). Cross-owner
    # is not-found, identical shape (issue #94).
    writable = (
        principal.workspace_id
        if principal.authenticated
        else (
            PUBLIC_WORKSPACE_ID
            if verifier is None and not auth_misconfigured()
            else None
        )
    )
    if job is None or job.workspace_id != writable:
        raise HTTPException(
            status_code=404, detail="No ingestion job for this document."
        )
    if job.status == "processing":
        # Idempotent: a worker already owns this job; never start a
        # second one.
        return _job_response(session_factory, job)
    if job.status == "succeeded":
        if store.embedded_chunk_count(
            session_factory, job.version_id
        ) >= job.chunks_total:
            raise HTTPException(
                status_code=409,
                detail="This document is already stored and searchable.",
            )
        # Succeeded on paper but embeddings missing (#82): demote to
        # failed (conditionally) so the atomic claim below can resume
        # it instead of presenting it as searchable forever.
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            only_if_status="succeeded",
            status="failed",
            error=jobs.plain_job_error("failed", "embeddings incomplete"),
        )
        job = jobs.get_ingestion_job(session_factory, document_id)
        if job is None:
            raise HTTPException(
                status_code=404, detail="No ingestion job for this document."
            )
        if job.status == "processing":
            return _job_response(session_factory, job)
    if store.staged_chunk_count(session_factory, job.version_id) != job.chunks_total:
        # Legacy failure or a crash before staging finished: the
        # missing chunk text is not in Postgres, so only a re-upload
        # can supply it. Do not burn a retry attempt.
        raise HTTPException(
            status_code=409,
            detail=(
                "This document cannot be resumed automatically — "
                "please upload the document again to retry."
            ),
        )
    claimed_job, outcome = jobs.claim_retry(
        session_factory, document_id, workspace_id=writable
    )
    if outcome == "processing" and claimed_job is not None:
        return _job_response(session_factory, claimed_job)
    if outcome == "cooldown":
        raise HTTPException(
            status_code=429,
            detail="Retry was just attempted — please wait a minute and try again.",
        )
    if outcome == "exhausted":
        raise HTTPException(
            status_code=409,
            detail=(
                "Retry limit reached for this document — "
                "please upload the document again to retry."
            ),
        )
    if outcome != "claimed" or claimed_job is None:
        raise HTTPException(
            status_code=409,
            detail="This document cannot be retried right now.",
        )
    try:
        schedule_ingestion(
            background_tasks,
            jobs.run_ingestion_job,
            session_factory,
            embedding_provider,
            document_id=document_id,
            version_id=claimed_job.version_id,
            model_provider=getattr(
                embedding_provider, "provider_name", PROVIDER_NAME
            ),
            model_name=embedding_provider.model_name,
            attempt_token=claimed_job.attempt_token,
        )
    except Exception as exc:
        logger.exception("Scheduling retry for %s failed", document_id)
        jobs.update_ingestion_job(
            session_factory,
            document_id,
            only_if_status="processing",
            attempt_token=claimed_job.attempt_token,
            status="failed",
            error=jobs.plain_job_error("failed", str(exc)),
        )
        raise HTTPException(
            status_code=500,
            detail="Retry could not be started — please try again.",
        ) from exc
    return _job_response(session_factory, claimed_job)


@app.delete("/api/v1/documents/{document_id}")
def delete_document(
    document_id: str,
    session_factory: SessionFactoryDep,
    principal: PrincipalDep,
    request: Request,
) -> dict[str, Any]:
    """Delete an owned private document (issue #94).

    Sign-in required; only the owner's private workspace can be
    deleted from — the public demo corpus is never deletable via
    the API, and cross-owner ids are not-found."""
    if not principal.authenticated:
        raise HTTPException(
            status_code=401, detail="Sign in to delete your documents."
        )
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    _enforce_write_rate(request, principal)
    job = jobs.get_ingestion_job(session_factory, document_id)
    if (
        job is not None
        and job.workspace_id == principal.workspace_id
        and job.status == "processing"
    ):
        # Deleting under a live worker would let it resurrect rows.
        raise HTTPException(
            status_code=409,
            detail="This document is still processing — wait for it to finish, then delete it.",
        )
    deleted = store.delete_document(
        session_factory,
        document_id,
        workspace_id=principal.workspace_id,
        include_job=True,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Unknown document.")
    return {"status": "deleted", "document_id": document_id}


@app.get("/api/v1/export")
def export_workspace(
    session_factory: SessionFactoryDep,
    principal: PrincipalDep,
    request: Request,
) -> dict[str, Any]:
    """Export the caller's own private workspace (issue #94):
    documents, chunk texts, and lineage. Never the demo corpus,
    never another user's data — the workspace filter is in SQL."""
    if not principal.authenticated:
        raise HTTPException(
            status_code=401, detail="Sign in to export your documents."
        )
    if session_factory is None:
        raise HTTPException(
            status_code=503,
            detail="Document store is not configured: DATABASE_URL is not set.",
        )
    _enforce_write_rate(request, principal)
    return {
        "workspace_id": principal.workspace_id,
        "documents": store.export_workspace(
            session_factory, principal.workspace_id
        ),
    }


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
    # Excluded documents (processing/failed/unticked) mean coverage
    # is not "all documents", whatever the caller passed (#80).
    effective_all = all_documents and not excluded
    if nothing_searched:
        label = (
            "Not searched yet: " + ", ".join(documents)
            if documents
            else "Searched: nothing yet"
        )
    elif effective_all:
        label = "Searched: all documents"
    elif documents:
        label = "Searched: " + ", ".join(documents)
    elif all_documents:
        label = "Searched: all stored documents"
    else:
        # Scoped, but no titles are known: name the shape of the
        # scope, never claim "all documents".
        label = "Searched: selected documents"
    if excluded and not nothing_searched:
        label += " (not searched yet: " + ", ".join(excluded) + ")"
    return ScopeInfo(
        documents=documents,
        all_documents=effective_all,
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
            passage=hit.result.chunk.text[:1800],
        )
        for hit in hits
    ]


def _cited_dense_gate_ok(hits, cited_ids) -> bool:
    """Issue #84: the dense gate is corpus-level (best score in
    scope), but an answer must rest on at least one cited chunk that
    itself clears the gate when its score is known. Otherwise a
    strong chunk elsewhere in scope could launder citations to
    below-bar lexical hits the gate never approved. Citations with
    unknown dense scores (legacy unembedded rows) do not fail this
    check on their own — absence of a score is not evidence against.
    """
    threshold = retrieval_service.min_evidence_score()
    scores = [
        hit.dense_score
        for hit in hits
        if hit.result.chunk.chunk_id in cited_ids and hit.dense_score is not None
    ]
    return not scores or any(score >= threshold for score in scores)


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
    workspace_ids: tuple[str, ...] = (PUBLIC_WORKSPACE_ID,),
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
    # Only stored documents can be sectioned; processing/failed rows
    # are named as not searched, never given a section (#80).
    listed = store.list_documents(session_factory, workspace_ids)
    stored = [doc for doc in listed if doc.status == "stored"]
    excluded_titles: list[str] = []
    if scope_ids:
        by_id = {doc.document_id: doc for doc in stored}
        candidates = [by_id[doc_id] for doc_id in scope_ids if doc_id in by_id]
        missing = [doc_id for doc_id in scope_ids if doc_id not in by_id]
        if missing:
            known_titles = store.document_titles(
                session_factory, missing, workspace_ids
            )
            excluded_titles = _clean_titles(
                [known_titles.get(doc_id) or "Untitled document" for doc_id in missing]
            )
    else:
        candidates = stored
        # Library-wide sections must not silently omit a document
        # still processing: name it as not searched yet, exactly as
        # the scoped path does (issue #70 honesty invariant).
        excluded_titles = _clean_titles(
            store.incomplete_document_titles(session_factory, workspace_ids)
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
            # A subject naming a known processing/failed document
            # must not fall through to another document's answer
            # under its name (#80): decline, naming it not searched.
            non_stored = [
                doc
                for doc in listed
                if doc.status != "stored"
                and " ".join((doc.title or "").split()).lower() == wanted
            ]
            if non_stored:
                title = (_clean_titles([non_stored[0].title]) or ["Untitled document"])[0]
                return _decline_response(
                    question=request.question,
                    kind="processing",
                    searched_titles=[title],
                    all_documents=False,
                    excluded_titles=[title],
                )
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
            logger.exception("Generation failed for broad section")
            raise HTTPException(
                status_code=502,
                detail="The answer service failed. Please try again.",
            ) from exc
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
            # The gate found evidence in this document but the model
            # produced no supported draft. Saying "no evidence was
            # found" would be false (issue #84): this is an unverified
            # section, with its validated labels in the coverage note.
            section.status = "unverified"
            section.text = unverified_section_text(section.title, topic)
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
            question=f"What does the document say about {topic}?",
        )
        if verification.ok and not _cited_dense_gate_ok(
            hits, set(verification.cited_ids)
        ):
            logger.warning(
                "Broad section for %s cited only below-gate chunks.",
                section.title,
            )
            section.status = "unverified"
            section.text = unverified_section_text(section.title, topic)
            continue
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
            evidence_by_id[chunk_id].model_copy(update={"passage": ""})
            for chunk_id in verification.cited_ids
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
    principal: PrincipalDep,
) -> QueryResponse:
    """Issue #92: one structured observability log line per query.

    The wrapper owns the observation (request id, counters, timers);
    the implementation below is unchanged trust behaviour. Provider
    wrappers count embedding/generation calls; the log carries counts
    and timings only — never question/document text or ids (see
    groundtruth.api.observability).
    """
    observation = QueryObservation()
    rate_key = principal.workspace_id or "anonymous"
    if not check_query_rate(rate_key):
        raise HTTPException(
            status_code=429,
            detail="Too many questions — please wait a minute and try again.",
        )
    scope_ids = _requested_scope_ids(request)
    observation.scope_size = len(scope_ids) if scope_ids else None
    wrapped_embedding = (
        CountingEmbeddingProvider(embedding_provider, observation)
        if embedding_provider is not None
        else None
    )
    wrapped_generation = (
        CountingGenerationProvider(generation_provider, observation)
        if generation_provider is not None
        else None
    )
    try:
        response = _query_impl(
            request,
            session_factory,
            wrapped_embedding,
            wrapped_generation,
            observation,
            principal,
        )
    except HTTPException as exc:
        observation.emit(decision="ERROR", status_code=exc.status_code)
        raise
    except (OperationalError, InterfaceError, PoolTimeoutError):
        # Converted to an honest 503 by _store_unavailable (#86); the
        # log must say what the client got, not 500 (review B4).
        observation.emit(decision="ERROR", status_code=503)
        raise
    except Exception:
        observation.emit(decision="ERROR", status_code=500)
        raise
    observation.evidence_count = len(response.evidence)
    observation.citation_count = len(response.citations)
    observation.emit(decision=response.decision, status_code=200)
    return response


def _query_impl(
    request: QueryRequest,
    session_factory,
    embedding_provider,
    generation_provider,
    observation: QueryObservation,
    principal: Principal = ANONYMOUS,
) -> QueryResponse:
    # Issue #94: every lookup below is confined to workspaces this
    # caller may read; cross-owner ids behave as unknown ids.
    workspace_ids = _readable_workspaces(principal, request.workspace_id)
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
        existing = store.existing_document_ids(
            session_factory, scope_ids, workspace_ids
        )
        for doc_id in scope_ids:
            if doc_id not in existing:
                known_job = jobs.get_ingestion_job(session_factory, doc_id)
                if (
                    known_job is not None
                    and known_job.workspace_id in workspace_ids
                ):
                    raise HTTPException(
                        status_code=404,
                        detail=(
                            "That document is not searchable yet "
                            f"(ingestion {known_job.status}); no scoped "
                            "search was performed."
                        ),
                    )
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
    # processing is not stored, so it falls through to the normal path
    # and its scoped "still being ingested" abstention.
    if is_topicless_question(request.question):
        stored = [
            doc
            for doc in store.list_documents(session_factory, workspace_ids)
            if doc.status == "stored"
        ]
        excluded_titles: list[str] = []
        if not scope_ids:
            excluded_titles = store.incomplete_document_titles(
                session_factory, workspace_ids
            )
        if scope_ids:
            by_id = {doc.document_id: doc for doc in stored}
            stored = [by_id[doc_id] for doc_id in scope_ids if doc_id in by_id]
            # Ticked but not stored = still processing/failed. Name
            # them as not searched instead of dropping them silently.
            missing = [doc_id for doc_id in scope_ids if doc_id not in by_id]
            if missing:
                known_titles = store.document_titles(
                    session_factory, missing, workspace_ids
                )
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
        search_started = time.perf_counter()
        try:
            return retrieval_service.search(
                session_factory,
                embedding_provider,
                text,
                top_k=top_k,
                document_ids=(scope_ids if doc_ids is None else doc_ids) or None,
                workspace_ids=workspace_ids,
            )
        except retrieval_service.UnknownDocumentError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except EmbeddingError as exc:
            # Provider internals stay in the server log (#80).
            logger.exception("Embedding failed during query search")
            raise HTTPException(
                status_code=502,
                detail=(
                    "The embedding service failed, so the question "
                    "could not be searched. Please try again."
                ),
            ) from exc
        finally:
            observation.record_search(
                (time.perf_counter() - search_started) * 1000.0
            )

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
                workspace_ids=workspace_ids,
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
    hit_index_by_chunk: dict[str, int] = {}
    for _part, outcome in supported:
        for hit in outcome.hits:
            chunk_id = hit.result.chunk.chunk_id
            if chunk_id in hit_index_by_chunk:
                # Same chunk retrieved for two parts: keep the hit
                # with the higher dense score (issue #84) — the
                # chunk cleared the gate for that part, and the
                # cited-chunk gate must judge it by its best score,
                # not by whichever part happened to surface it first.
                existing = hits[hit_index_by_chunk[chunk_id]]
                if (hit.dense_score or -1) > (existing.dense_score or -1):
                    hits[hit_index_by_chunk[chunk_id]] = hit
                continue
            hit_index_by_chunk[chunk_id] = len(hits)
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
        logger.exception("Generation failed during query")
        raise HTTPException(
            status_code=502,
            detail="The answer service failed. Please try again.",
        ) from exc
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
            kind="unsupported_draft" if split.not_found else "verification_failed",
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
        question=request.question,
    )
    if verification.ok and not _cited_dense_gate_ok(
        hits, set(verification.cited_ids)
    ):
        logger.warning("Answer cited only below-gate chunks; withholding it.")
        return _decline_response(
            question=request.question,
            kind="verification_failed",
            searched_titles=searched_titles,
            all_documents=not scope_ids,
            excluded_titles=excluded_titles,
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
    citations = [
        by_chunk_id[chunk_id].model_copy(update={"passage": ""})
        for chunk_id in verification.cited_ids
    ]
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
