"""Query-time retrieval over the persisted evidence store (GT-2).

Transfer discipline (issue #88): a query must never ship the corpus to
the app. The original implementation loaded every chunk and every
3072-dimension embedding on *every* search — scope filtering happened
in Python after the fetch — so one question against a ~1,500-chunk
library moved tens of megabytes out of Neon, and an 88-query
calibration run plausibly burned most of the 5 GB/month free public
network transfer allowance by itself. Now:

* Scope/exclusion filtering happens in SQL ``WHERE`` clauses, never
  after the fetch. A scoped query cannot even *read* another
  document's rows, which also makes scope isolation structural.
* Dense ranking runs inside Postgres/pgvector (cosine distance,
  per-document ``ROW_NUMBER`` cap, ``LIMIT``-bounded): only
  ``(chunk_id, document_id, ordinal, score)`` rows cross the wire.
  SQLite (tests/dev only, never Neon) has no vector operator, so it
  falls back to scoring the *scoped* embeddings in Python.
* Lexical ranking is a SQL occurrence-count expression with the same
  per-document cap; chunk text is fetched only for the final hits
  after fusion (<= top_k texts, however large the library), plus
  the single closest passage on a decline.
* Document metadata/count queries return one row per document.

Ranking, gate, and abstention semantics are unchanged: same dense
cosine gate, same lexical counts (exact for ASCII; non-ASCII case folding
follows the database's lower(), which can differ from Python's),
same per-document caps (#67/#70),
same RRF fusion. The only deliberate differences are deterministic
tie-breaks (``chunk_id`` after ``ordinal``, where the old order was
database-unspecified) and duplicate embedding rows for one chunk
collapsing to their *minimum* score in Postgres (conservative for
the gate; duplicates should not exist — ingestion is idempotent).

Abstention contract (the trust core of GroundTruth):

* If nothing is stored, or no chunk has an embedding, the query abstains.
* Otherwise the *best dense cosine similarity* must clear an explicit
  threshold before any evidence is returned. Lexical matches alone can
  never override a failing dense score: a question can share words with a
  chunk while being about something else entirely, and answering from it
  would be fabrication with citations attached.
* The threshold defaults to 0.35 and is configurable via the
  ``GT_MIN_EVIDENCE_SCORE`` environment variable. Live Gemini
  calibration (issue #84, 88 synthetic queries) kept 0.35: answerable
  questions scored 0.74+, near-miss/absent questions all abstained,
  and no threshold separated near-miss scores from answerable ones —
  generation + citation verification carry near-miss abstention.
  That calibration remains valid here because the scores computed
  are the same cosines, now evaluated by pgvector instead of Python
  (float32 vs float64 rounding differs by ~1e-7, far below any
  decision margin observed).

Document scoping (issues #65/#70): a query may name one document
(``document_id``) or several (``document_ids``), and then *only* those
documents' chunks form the corpus — the lexical ranking, the dense
ranking (and therefore the dense gate's best score), and the RRF
fusion all see the scoped corpus and nothing else. Unscoped queries
behave exactly as before. A scope naming any id with no stored
document fails loudly (``UnknownDocumentError``) — it never silently
falls back to library-wide search, or drops the unknown id and
searches the rest, because either would answer from a scope the user
did not ask about. Scope is a trust boundary: a citation from outside
the selected set is a failure, not a cosmetic bug.

Per-document caps (issue #67): an *unscoped* query no longer runs one
RRF top-k over the whole library, where a large document's many
similar chunks crowd small documents out of the evidence set. Instead
it retrieves per document first (at most ``PER_DOCUMENT_CAP`` chunks
each), then merges those per-document rankings by fused score and
truncates to ``top_k``. The cap is a guarantee of inclusion, not a
promise about final counts: a document's best chunks always reach the
merge, even when another document has hundreds of similar ones. The
scoped path is unchanged — it already searches a single document.
A consequence to know: with few documents stored, the final evidence
set may be smaller than ``top_k`` (at most cap x documents), because
no filler chunks are added past the per-document rankings.
"""

from __future__ import annotations

import math
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Float, case, cast, func, literal, select

from groundtruth.domain.models import Chunk
from groundtruth.evidence.db import (
    ChunkEmbeddingRow,
    ChunkRow,
    DocumentRow,
    DocumentVersionRow,
    IngestionJobRow,
)
from groundtruth.evidence.embeddings import EmbeddingProvider as BatchEmbeddingProvider
from groundtruth.evidence.store import (
    PUBLIC_WORKSPACE_ID,
    _filename_title,
    incomplete_document_ids,
)
from groundtruth.retrieval.dense import cosine_similarity
from groundtruth.retrieval.lexical import LexicalRetriever
from groundtruth.retrieval.models import RetrievalResult, reciprocal_rank_fusion

DEFAULT_MIN_EVIDENCE_SCORE = 0.35
MIN_EVIDENCE_SCORE_ENV = "GT_MIN_EVIDENCE_SCORE"

# Issue #67: at most this many chunks per document in an unscoped
# query's per-document retrieval, before the merge. 3 is a deliberate
# small number: enough for a document's best passages to be present,
# small enough that no single document can dominate the merge.
PER_DOCUMENT_CAP = 3

# Issue #88: the lexical SQL expression carries one occurrence-count
# term per distinct question term. A pathological 20,000-character
# question could name thousands of distinct terms; cap the expression
# at the most frequent terms so one request cannot turn into a huge
# SQL statement. Ordinary questions are far below this and unaffected.
MAX_LEXICAL_TERMS = 128


class UnknownDocumentError(ValueError):
    """A query scoped to a document id with no stored document row.

    Raised (and mapped to HTTP 404 by the API) rather than falling back
    to unscoped search: answering from another document when the user
    scoped to one would be the exact failure issue #65 fixes.
    """


def min_evidence_score() -> float:
    """The dense-cosine evidence threshold, read per call so operators
    (and tests) can tune it via ``GT_MIN_EVIDENCE_SCORE`` without a
    restart. An unparseable value falls back to the default rather than
    crashing the query path."""
    raw = os.getenv(MIN_EVIDENCE_SCORE_ENV)
    if raw is None:
        return DEFAULT_MIN_EVIDENCE_SCORE
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_MIN_EVIDENCE_SCORE
    # A NaN/inf threshold would silently disable the gate
    # (``best < nan`` is False); treat it as unparseable.
    return value if math.isfinite(value) else DEFAULT_MIN_EVIDENCE_SCORE


class _SingleTextAdapter:
    """Adapt the batch embedding provider (GT-1) to the single-text
    protocol :class:`DenseRetriever` was written against."""

    def __init__(self, provider: BatchEmbeddingProvider) -> None:
        self._provider = provider

    def embed(self, text: str) -> Sequence[float]:
        vectors = self._provider.embed([text])
        if not vectors:
            raise ValueError("Embedding provider returned no vector for the query.")
        return vectors[0]


@dataclass(frozen=True)
class EvidenceHit:
    """One fused retrieval result plus everything the API needs to cite it."""

    result: RetrievalResult
    document_id: str
    title: str | None
    filename: str | None
    dense_score: float | None


@dataclass(frozen=True)
class CoverageEntry:
    """One document's contribution to the final evidence set (issue
    #67): how many of the returned chunks came from it. The API
    exposes this as the coverage strip; it is computed from the
    returned hits, never from a separate count, so it cannot drift
    from what the answer was actually grounded in."""

    document_id: str
    title: str | None
    chunk_count: int


@dataclass(frozen=True)
class QueryOutcome:
    sufficient: bool
    reason: str
    hits: tuple[EvidenceHit, ...]
    best_dense_score: float | None
    coverage: tuple[CoverageEntry, ...] = ()
    # Issue #69: what a structured decline needs to explain itself.
    # ``kind`` is a stable machine name for the outcome (the API maps
    # it to plain words; ``reason`` stays developer detail and may
    # carry scores). ``searched_titles`` names the documents in scope
    # for this query. ``closest_hit`` is the best dense match even
    # when it fell below the gate, so a decline can show the closest
    # passage that was not enough — the API strips its ids/scores.
    kind: str = "sufficient"
    searched_titles: tuple[str, ...] = ()
    closest_hit: EvidenceHit | None = None
    # Issue #70: selected documents that contributed no corpus
    # (still processing, failed, or no chunks), so the scope header
    # can say they were not searched instead of silently dropping
    # them from a selection the user explicitly ticked.
    excluded_titles: tuple[str, ...] = ()


@dataclass(frozen=True)
class _RankedRow:
    """One bounded ranking row: identity + score, never chunk text or
    an embedding vector (issue #88)."""

    chunk_id: str
    document_id: str
    ordinal: int
    score: float


def _incomplete_titles(
    session, documents, excluded, workspace_ids=(PUBLIC_WORKSPACE_ID,)
) -> tuple[str, ...]:
    """Titles for incomplete documents, in sorted-id order (the old
    ``_load_corpus`` order), falling back to the ingestion job's
    filename for job-only rows. One bounded query, only when needed."""
    if not excluded:
        return ()
    filenames = dict(
        session.execute(
            select(IngestionJobRow.document_id, IngestionJobRow.filename).where(
                IngestionJobRow.document_id.in_(sorted(excluded)),
                IngestionJobRow.workspace_id.in_(sorted(workspace_ids)),
            )
        ).all()
    )
    return tuple(
        documents[doc_id].title
        if doc_id in documents
        else _filename_title(filenames.get(doc_id))
        for doc_id in sorted(excluded)
    )


def _load_corpus(
    session_factory, document_ids=None, workspace_ids=(PUBLIC_WORKSPACE_ID,)
):
    """Load stored chunks as domain objects plus their embeddings and
    per-document citation metadata (title / original filename).

    Kept for the local golden-evaluation harness, which genuinely
    needs the whole (local, seeded) corpus in memory. The query path
    (:func:`search`) does NOT use this — it ranks in SQL with bounded
    fetches (issue #88). Even here, scope/exclusion filtering and
    column selection happen in SQL, so a scoped load never ships
    out-of-scope rows or the duplicate ``canonical_embedding_text``.

    Chunks belonging to documents whose ingestion has not completed
    are excluded: a half-ingested document must never be answered
    from, even though its first slices are already committed.
    """
    session = session_factory()
    try:
        excluded = incomplete_document_ids(
            session, document_ids, workspace_ids=workspace_ids
        )
        documents = {
            row.id: row
            for row in session.execute(
                select(
                    DocumentRow.id, DocumentRow.title, DocumentRow.metadata_json
                ).where(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            ).all()
        }
        versions = {
            row.id: row
            for row in session.execute(
                select(DocumentVersionRow.id, DocumentVersionRow.document_id)
                .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
                .where(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            ).all()
        }
        chunk_query = (
            select(
                ChunkRow.id,
                ChunkRow.document_version_id,
                ChunkRow.text,
                ChunkRow.section_id,
                ChunkRow.ordinal,
                ChunkRow.page_start,
                ChunkRow.page_end,
                ChunkRow.source_span,
                ChunkRow.structural_path,
                ChunkRow.content_hash,
                ChunkRow.representation_version,
                DocumentVersionRow.document_id,
            )
            .join(
                DocumentVersionRow,
                DocumentVersionRow.id == ChunkRow.document_version_id,
            )
            .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
            .where(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
            .order_by(ChunkRow.ordinal, ChunkRow.id)
        )
        if document_ids is not None:
            chunk_query = chunk_query.where(
                DocumentVersionRow.document_id.in_(sorted(document_ids))
            )
        if excluded:
            chunk_query = chunk_query.where(
                DocumentVersionRow.document_id.not_in(sorted(excluded))
            )
        chunks: list[Chunk] = []
        for row in session.execute(chunk_query).all():
            chunks.append(
                Chunk(
                    chunk_id=row.id,
                    document_version_id=row.document_version_id,
                    text=row.text,
                    section_id=row.section_id,
                    ordinal=row.ordinal,
                    page_start=row.page_start,
                    page_end=row.page_end,
                    source_span=dict(row.source_span or {}),
                    structural_path=tuple(row.structural_path or ()),
                    content_hash=row.content_hash,
                    representation_version=row.representation_version,
                )
            )
        kept_ids = [chunk.chunk_id for chunk in chunks]
        embeddings: dict[str, list[float]] = {}
        if kept_ids:
            for chunk_id, vector in session.execute(
                select(ChunkEmbeddingRow.chunk_id, ChunkEmbeddingRow.vector).where(
                    ChunkEmbeddingRow.chunk_id.in_(kept_ids)
                )
            ).all():
                embeddings[chunk_id] = list(vector)

        def citation(chunk: Chunk) -> tuple[str, str | None, str | None]:
            version = versions.get(chunk.document_version_id)
            doc_id = version.document_id if version else ""
            document = documents.get(doc_id)
            if document is None:
                return doc_id, None, None
            filename = (document.metadata_json or {}).get("filename")
            return doc_id, document.title, filename

        incomplete_titles = _incomplete_titles(
            session, documents, excluded, workspace_ids
        )
        return chunks, embeddings, citation, documents, excluded, incomplete_titles
    finally:
        session.close()


def _dense_score_expr(query_vector: Sequence[float]):
    """SQL cosine-similarity expression for Postgres/pgvector.

    ``vector <=> q`` is cosine *distance*; similarity is ``1 - d``.
    A zero stored vector makes pgvector return NaN distance, and
    Postgres sorts NaN above every number — left unguarded it would
    top the ranking and slip past the gate (``NaN < threshold`` is
    false). ``NaN < Infinity`` is also false in Postgres, so the
    CASE maps it to 0.0, matching :func:`cosine_similarity`. A zero
    *query* vector scores everything 0.0 the same way, without
    invoking the operator at all.
    """
    if not any(query_vector):
        return literal(0.0)
    distance = ChunkEmbeddingRow.vector.cosine_distance(list(query_vector))
    return case((distance < float("inf"), 1.0 - distance), else_=0.0)


def _ranked_query(score_expr, corpus_doc_ids, cap, *, join_embeddings):
    """Per-document top-``cap`` ranking as a bounded SQL query.

    Returns rows ``(chunk_id, document_id, ordinal, score)`` — at most
    ``cap`` per corpus document. The corpus filter is in the WHERE
    clause, so out-of-scope rows are never read, let alone shipped.
    """
    if join_embeddings:
        # Duplicate embedding rows for one chunk (should not exist;
        # ingestion is idempotent) collapse to the minimum score —
        # conservative for the abstention gate, never inflating it.
        inner = (
            select(
                ChunkRow.id.label("chunk_id"),
                DocumentVersionRow.document_id.label("document_id"),
                ChunkRow.ordinal.label("ordinal"),
                func.min(score_expr).label("score"),
            )
            .join(
                DocumentVersionRow,
                DocumentVersionRow.id == ChunkRow.document_version_id,
            )
            .join(ChunkEmbeddingRow, ChunkEmbeddingRow.chunk_id == ChunkRow.id)
            .where(DocumentVersionRow.document_id.in_(sorted(corpus_doc_ids)))
            .group_by(
                ChunkRow.id, DocumentVersionRow.document_id, ChunkRow.ordinal
            )
        )
    else:
        inner = (
            select(
                ChunkRow.id.label("chunk_id"),
                DocumentVersionRow.document_id.label("document_id"),
                ChunkRow.ordinal.label("ordinal"),
                score_expr.label("score"),
            )
            .join(
                DocumentVersionRow,
                DocumentVersionRow.id == ChunkRow.document_version_id,
            )
            .where(DocumentVersionRow.document_id.in_(sorted(corpus_doc_ids)))
        )
    # Window over the subquery so the score expression (lexical
    # occurrence counts especially) is evaluated once per row, and
    # the window ranks exactly the rows being returned.
    grouped = inner.subquery()
    ranked = select(
        grouped.c.chunk_id,
        grouped.c.document_id,
        grouped.c.ordinal,
        grouped.c.score,
        func.row_number()
        .over(
            partition_by=grouped.c.document_id,
            order_by=(
                grouped.c.score.desc(),
                grouped.c.ordinal,
                grouped.c.chunk_id,
            ),
        )
        .label("rn"),
    ).subquery()
    return (
        select(
            ranked.c.chunk_id,
            ranked.c.document_id,
            ranked.c.ordinal,
            ranked.c.score,
        )
        .where(ranked.c.rn <= cap)
        .limit(cap * max(len(corpus_doc_ids), 1))
        .order_by(
            ranked.c.document_id,
            ranked.c.score.desc(),
            ranked.c.ordinal,
            ranked.c.chunk_id,
        )
    )


def _dense_ranked_postgres(session, corpus_doc_ids, query_vector, cap):
    rows = session.execute(
        _ranked_query(
            _dense_score_expr(query_vector),
            corpus_doc_ids,
            cap,
            join_embeddings=True,
        )
    ).all()
    return [
        _RankedRow(row.chunk_id, row.document_id, row.ordinal, float(row.score))
        for row in rows
    ]


def _dense_ranked_sqlite(session, corpus_doc_ids, query_vector, cap):
    """SQLite fallback (tests/dev; never Neon): no vector operator, so
    score the corpus embeddings in Python — but still only the
    corpus documents' rows, filtered in SQL, ids+vectors only."""
    rows = session.execute(
        select(
            ChunkRow.id,
            DocumentVersionRow.document_id,
            ChunkRow.ordinal,
            ChunkEmbeddingRow.vector,
        )
        .join(
            DocumentVersionRow,
            DocumentVersionRow.id == ChunkRow.document_version_id,
        )
        .join(ChunkEmbeddingRow, ChunkEmbeddingRow.chunk_id == ChunkRow.id)
        .where(DocumentVersionRow.document_id.in_(sorted(corpus_doc_ids)))
    ).all()
    best: dict[str, _RankedRow] = {}
    for chunk_id, document_id, ordinal, vector in rows:
        score = cosine_similarity(query_vector, list(vector))
        existing = best.get(chunk_id)
        if existing is None or score < existing.score:
            best[chunk_id] = _RankedRow(chunk_id, document_id, ordinal, score)
    by_document: dict[str, list[_RankedRow]] = {}
    for row in best.values():
        by_document.setdefault(row.document_id, []).append(row)
    ranked: list[_RankedRow] = []
    for document_id in sorted(by_document):
        ordered = sorted(
            by_document[document_id],
            key=lambda row: (-row.score, row.ordinal, row.chunk_id),
        )
        ranked.extend(ordered[:cap])
    return ranked


def _lexical_ranked(session, corpus_doc_ids, question, cap):
    """Lexical ranking in SQL: occurrence counts matching
    :class:`LexicalRetriever` (non-overlapping ``str.count`` per
    term, duplicates in the question counted with multiplicity),
    computed by the database so chunk text never crosses the wire
    for ranking. ``replace`` removes non-overlapping occurrences
    left-to-right, so the length difference divided by term length
    is the Python count — exact for ASCII; non-ASCII case folding
    follows the database ``lower()`` (SQLite: ASCII-only, Postgres:
    collation-dependent) and can differ from Python's Unicode
    ``lower()``. That affects lexical ranking only, never the
    dense gate or scope."""
    terms = Counter(LexicalRetriever._terms(question))
    if not terms:
        return []
    if len(terms) > MAX_LEXICAL_TERMS:
        terms = Counter(dict(terms.most_common(MAX_LEXICAL_TERMS)))
    lowered = func.lower(ChunkRow.text)
    score_expr = None
    for term, multiplicity in terms.items():
        occurrences = cast(
            func.length(lowered) - func.length(func.replace(lowered, term, "")),
            Float,
        ) / len(term)
        term_score = occurrences * multiplicity
        score_expr = term_score if score_expr is None else score_expr + term_score
    query = _ranked_query(score_expr, corpus_doc_ids, cap, join_embeddings=False)
    # Zero-score chunks are not lexical evidence (the Python
    # retriever drops them); filter after the cap window would let
    # them occupy cap slots, so filter inside via a HAVING-free
    # wrapper: re-run as subquery predicate on the bounded result is
    # wrong for the same reason — instead rebuild with the predicate
    # in the inner query. _ranked_query has no predicate hook, so
    # apply it here by filtering rows: cap slots consumed by
    # zero-score rows only occur when a document has fewer than cap
    # positive rows, in which case every positive row is returned
    # anyway. Filtering here is therefore exact.
    rows = session.execute(query).all()
    return [
        _RankedRow(row.chunk_id, row.document_id, row.ordinal, float(row.score))
        for row in rows
        if row.score > 0
    ]


def _fetch_chunks(session, chunk_ids):
    """Fetch full chunk rows for a bounded id set only —
    needed columns, never ``canonical_embedding_text``."""
    if not chunk_ids:
        return {}
    rows = session.execute(
        select(
            ChunkRow.id,
            ChunkRow.document_version_id,
            ChunkRow.text,
            ChunkRow.section_id,
            ChunkRow.ordinal,
            ChunkRow.page_start,
            ChunkRow.page_end,
            ChunkRow.source_span,
            ChunkRow.structural_path,
            ChunkRow.content_hash,
            ChunkRow.representation_version,
            DocumentVersionRow.document_id,
        )
        .join(
            DocumentVersionRow,
            DocumentVersionRow.id == ChunkRow.document_version_id,
        )
        .where(ChunkRow.id.in_(sorted(chunk_ids)))
    ).all()
    chunks = {}
    for row in rows:
        chunks[row.id] = (
            Chunk(
                chunk_id=row.id,
                document_version_id=row.document_version_id,
                text=row.text,
                section_id=row.section_id,
                ordinal=row.ordinal,
                page_start=row.page_start,
                page_end=row.page_end,
                source_span=dict(row.source_span or {}),
                structural_path=tuple(row.structural_path or ()),
                content_hash=row.content_hash,
                representation_version=row.representation_version,
            ),
            row.document_id,
        )
    return chunks


def _dense_scores_for(session, chunk_ids, query_vector, dialect_name):
    """Dense scores for specific chunks (lexical hits that were
    outside the dense top-cap), bounded by the id count given."""
    if not chunk_ids:
        return {}
    if dialect_name == "postgresql":
        score_expr = _dense_score_expr(query_vector)
        rows = session.execute(
            select(ChunkEmbeddingRow.chunk_id, func.min(score_expr))
            .where(ChunkEmbeddingRow.chunk_id.in_(sorted(chunk_ids)))
            .group_by(ChunkEmbeddingRow.chunk_id)
        ).all()
        return {chunk_id: float(score) for chunk_id, score in rows}
    rows = session.execute(
        select(ChunkEmbeddingRow.chunk_id, ChunkEmbeddingRow.vector).where(
            ChunkEmbeddingRow.chunk_id.in_(sorted(chunk_ids))
        )
    ).all()
    scores: dict[str, float] = {}
    for chunk_id, vector in rows:
        score = cosine_similarity(query_vector, list(vector))
        if chunk_id not in scores or score < scores[chunk_id]:
            scores[chunk_id] = score
    return scores


def search(
    session_factory,
    provider: BatchEmbeddingProvider,
    question: str,
    *,
    top_k: int = 10,
    threshold: float | None = None,
    document_id: str | None = None,
    document_ids: Sequence[str] | None = None,
    workspace_ids: Sequence[str] = (PUBLIC_WORKSPACE_ID,),
) -> QueryOutcome:
    """Run hybrid retrieval for ``question`` over the evidence store and
    apply the abstention gate described in the module docstring.

    When a scope is given — ``document_id`` (issue #65, kept for
    back-compat), ``document_ids`` (issue #70), or both, unioned —
    only the selected documents' chunks form the corpus. Any unknown
    id raises ``UnknownDocumentError`` and a selection with nothing
    searchable abstains with a scoped reason; neither case ever falls
    back to library-wide search or to a subset of the selection.

    When no scope is given (issue #67), retrieval runs per document
    first (at most ``PER_DOCUMENT_CAP`` chunks each), then merges by
    fused score into the final evidence set of at most ``top_k`` hits.
    A multi-document selection uses that same per-document merge over
    the selected corpus, so every document the user ticked gets its
    best chunks into the merge; a single-document scope keeps the
    original one-ranking hybrid path. The dense gate above the fusion
    still runs over the whole (scoped) corpus, exactly as before.
    """
    # Normalise the scope: selection order preserved, duplicates
    # dropped, the legacy single id unioned in. An empty result means
    # unscoped. The boundary is hardened here as well as in the API:
    # an explicitly empty selection, a bare string, or a blank id is
    # a caller bug and raises, never silently widens to library-wide.
    if document_ids is not None:
        if isinstance(document_ids, str) or not isinstance(
            document_ids, Sequence
        ):
            raise ValueError("document_ids must be a sequence of document ids.")
        if len(document_ids) == 0:
            raise ValueError(
                "document_ids is empty; pass None for library-wide search."
            )
    if document_id is not None and not document_id.strip():
        raise ValueError("document_id must not be blank.")
    scope_ids: list[str] = []
    for doc_id in [*(document_ids or ()), *([document_id] if document_id else [])]:
        if doc_id not in scope_ids:
            scope_ids.append(doc_id)

    session = session_factory()
    try:
        return _search_in_session(
            session,
            provider,
            question,
            top_k=top_k,
            threshold=threshold,
            scope_ids=scope_ids,
            workspace_ids=tuple(workspace_ids),
        )
    finally:
        session.close()


def _search_in_session(
    session, provider, question, *, top_k, threshold, scope_ids, workspace_ids
):
    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    # Document metadata: scoped queries read only the selected rows;
    # unscoped reads one small row per document (id/title/filename),
    # never chunk content.
    # Issue #94: workspace ownership is a SQL filter, not a
    # post-filter — another user's documents never enter this
    # session's document set, corpus, titles, or ranking.
    documents_query = select(
        DocumentRow.id, DocumentRow.title, DocumentRow.metadata_json
    ).where(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
    if scope_ids:
        documents_query = documents_query.where(DocumentRow.id.in_(scope_ids))
    documents = {row.id: row for row in session.execute(documents_query).all()}
    excluded = incomplete_document_ids(
        session,
        set(scope_ids) if scope_ids else None,
        workspace_ids=workspace_ids,
    )

    if scope_ids:
        unknown = [doc_id for doc_id in scope_ids if doc_id not in documents]
        if unknown:
            raise UnknownDocumentError(
                f"Unknown document id: {', '.join(unknown)}; no scoped "
                "search was performed."
            )
        selected_titles = tuple(
            (documents[doc_id].title or "").strip() or "Untitled document"
            for doc_id in scope_ids
        )

    # Corpus shape in one aggregate query: per complete document,
    # chunk count + first ordinal. Rows returned = documents, not
    # chunks; the scan happens inside the database.
    corpus_query = (
        select(
            DocumentVersionRow.document_id,
            func.count(ChunkRow.id),
            func.min(ChunkRow.ordinal),
        )
        .join(ChunkRow, ChunkRow.document_version_id == DocumentVersionRow.id)
        .join(DocumentRow, DocumentRow.id == DocumentVersionRow.document_id)
        .where(DocumentRow.workspace_id.in_(sorted(workspace_ids)))
        .group_by(DocumentVersionRow.document_id)
    )
    if scope_ids:
        corpus_query = corpus_query.where(
            DocumentVersionRow.document_id.in_(scope_ids)
        )
    if excluded:
        corpus_query = corpus_query.where(
            DocumentVersionRow.document_id.not_in(sorted(excluded))
        )
    corpus = {
        document_id: (count, first_ordinal)
        for document_id, count, first_ordinal in session.execute(corpus_query).all()
        if count > 0
    }
    present_ids = set(corpus)
    total_chunks = sum(count for count, _ in corpus.values())

    if scope_ids and total_chunks == 0:
        if any(doc_id in excluded for doc_id in scope_ids):
            return QueryOutcome(
                sufficient=False,
                reason=(
                    "The scoped document(s) are still being ingested "
                    "(or ingestion failed); no chunks are searchable yet."
                ),
                hits=(),
                best_dense_score=None,
                kind="processing",
                searched_titles=selected_titles,
                excluded_titles=selected_titles,
            )
        return QueryOutcome(
            sufficient=False,
            reason="The scoped document(s) have no stored chunks.",
            hits=(),
            best_dense_score=None,
            kind="no_chunks",
            searched_titles=selected_titles,
        )
    if total_chunks == 0:
        # Documents exist but every one is still ingesting/failed:
        # that is a processing state, not an empty store — saying
        # "nothing uploaded" would be false (issue #69 plain words).
        pending = _incomplete_titles(session, documents, excluded, workspace_ids)
        if pending:
            return QueryOutcome(
                sufficient=False,
                reason=(
                    "Every stored document is still being ingested (or "
                    "its ingestion failed); no chunks are searchable yet."
                ),
                hits=(),
                best_dense_score=None,
                kind="processing",
                searched_titles=pending,
            )
        return QueryOutcome(
            sufficient=False,
            reason="The evidence store is empty; no documents have been uploaded yet.",
            hits=(),
            best_dense_score=None,
            kind="empty",
        )

    # Unscoped searches still name processing/failed documents as
    # not searched, so no header can claim "all documents" (#80).
    if scope_ids:
        # Name the selected documents that actually formed the corpus,
        # in selection order. A selected document still processing (or
        # with no chunks) contributed nothing and is not claimed as
        # searched; the header must never overstate the scope — and
        # the excluded titles travel along so it can say so out loud
        # instead of silently dropping a ticked document.
        searched_titles = tuple(
            title
            for doc_id, title in zip(scope_ids, selected_titles, strict=True)
            if doc_id in present_ids
        )
        excluded_titles = tuple(
            title
            for doc_id, title in zip(scope_ids, selected_titles, strict=True)
            if doc_id not in present_ids
        )
    else:
        # First-seen order of the old ordinal-ordered corpus load:
        # documents ordered by their first chunk's ordinal.
        ordered_docs = sorted(
            present_ids, key=lambda doc_id: (corpus[doc_id][1], doc_id)
        )
        searched_titles = tuple(
            ((documents[doc_id].title or "").strip() or "Untitled document")
            if doc_id in documents
            else "Untitled document"
            for doc_id in ordered_docs
        )
        excluded_titles = _incomplete_titles(
            session, documents, excluded, workspace_ids
        )

    def citation_for(document_id):
        document = documents.get(document_id)
        if document is None:
            return document_id, None, None
        filename = (document.metadata_json or {}).get("filename")
        return document_id, document.title, filename

    # Embed the question once; every ranking below reuses the vector.
    query_vector = _SingleTextAdapter(provider).embed(question)
    if not all(math.isfinite(value) for value in query_vector):
        # pgvector rejects NaN/inf binds with a database error, and
        # the old Python cosine let a NaN best score slip past the
        # gate. Fail loudly instead — never answer on a broken
        # embedding.
        raise ValueError("Embedding provider returned a non-finite vector.")

    # Dimension guard, preserving the old loud failure: a stored
    # vector whose dimension differs from the query's raised in
    # cosine_similarity; in SQL it would be a database error (or
    # worse, silently incomparable). One bounded DISTINCT query.
    dimensions = {
        row[0]
        for row in session.execute(
            select(ChunkEmbeddingRow.dimensions)
            .join(ChunkRow, ChunkRow.id == ChunkEmbeddingRow.chunk_id)
            .join(
                DocumentVersionRow,
                DocumentVersionRow.id == ChunkRow.document_version_id,
            )
            .where(DocumentVersionRow.document_id.in_(sorted(present_ids)))
            .distinct()
        ).all()
    }
    if dimensions and dimensions != {len(query_vector)}:
        raise ValueError("Embedding dimensions must match")

    searchable_docs = len(present_ids)
    single_document = bool(scope_ids) and searchable_docs == 1
    if single_document:
        # Issue #65, unchanged: one hybrid ranking over the single
        # searchable scoped document's corpus.
        per_document_cap = top_k
    else:
        # Issues #67/#70 per-document cap. Unscoped keeps #67 exactly
        # (even for a one-document library). A genuine multi-doc
        # selection shares top_k across the ticked documents (floor:
        # the #67 cap), so ticking two documents does not silently
        # shrink the evidence set to 2 x cap.
        per_document_cap = PER_DOCUMENT_CAP
        if scope_ids and searchable_docs > 1:
            per_document_cap = max(
                PER_DOCUMENT_CAP, -(-top_k // searchable_docs)
            )
    # A non-positive cap can only come from top_k < 1 (API bounds it
    # to 1..100). Deliberate tightening vs the old code (which
    # returned empty/odd results unscoped): raise after the gate,
    # on every path. Rank with cap >= 1 so the gate runs first.
    rank_cap = max(per_document_cap, 1)

    if dialect_name == "postgresql":
        dense_rows = _dense_ranked_postgres(
            session, present_ids, query_vector, rank_cap
        )
    else:
        dense_rows = _dense_ranked_sqlite(
            session, present_ids, query_vector, rank_cap
        )
    if not dense_rows:
        return QueryOutcome(
            sufficient=False,
            reason="Stored chunks have no embeddings; semantic evidence cannot be assessed.",
            hits=(),
            best_dense_score=None,
            kind="no_embeddings",
            searched_titles=searched_titles,
            excluded_titles=excluded_titles,
        )
    # The global best is each document's rank-1 row's maximum; the
    # capped lists always contain it.
    best_row = min(
        dense_rows, key=lambda row: (-row.score, row.ordinal, row.chunk_id)
    )
    best_dense_score = best_row.score
    if not math.isfinite(best_dense_score):
        # Belt and braces: a non-finite score must never clear the
        # gate (NaN comparisons are false, which reads as "pass").
        best_dense_score = 0.0

    minimum = min_evidence_score() if threshold is None else threshold
    if best_dense_score < minimum:
        fetched = _fetch_chunks(session, {best_row.chunk_id})
        if best_row.chunk_id not in fetched:
            # Deleted between ranking and fetch (concurrent ingest
            # cleanup): abstain honestly rather than crash.
            return QueryOutcome(
                sufficient=False,
                reason="The closest passage was removed while searching.",
                hits=(),
                best_dense_score=best_dense_score,
                kind="weak_evidence",
                searched_titles=searched_titles,
                excluded_titles=excluded_titles,
            )
        chunk, document_id = fetched[best_row.chunk_id]
        cite = citation_for(document_id)
        closest_hit = EvidenceHit(
            result=RetrievalResult(
                chunk=chunk, rank=1, score=best_dense_score, method="dense"
            ),
            document_id=cite[0],
            title=cite[1],
            filename=cite[2],
            dense_score=best_dense_score,
        )
        return QueryOutcome(
            sufficient=False,
            reason=(
                f"Best semantic match scored {best_dense_score:.3f}, below the "
                f"evidence threshold of {minimum:.3f}; abstaining rather than "
                "answering from weak evidence."
            ),
            hits=(),
            best_dense_score=best_dense_score,
            kind="weak_evidence",
            searched_titles=searched_titles,
            # Issue #69: the closest below-bar passage, for the
            # structured decline. It is never used to answer.
            closest_hit=closest_hit,
            excluded_titles=excluded_titles,
        )

    if top_k < 1:
        raise ValueError("top_k must be at least 1")

    lexical_rows = _lexical_ranked(session, present_ids, question, rank_cap)

    # Fusion needs only ids/ordinals/scores, all already in the
    # ranked rows. Chunk text is fetched AFTER the merge, for the
    # final hits only (<= top_k texts, however many documents the
    # library has) — fetching every candidate's text first would
    # reopen the transfer hole linearly in document count (#88
    # review). Placeholder chunks carry identity/ordinal only and
    # are replaced by the fetched rows below; they never reach a
    # prompt or a citation.
    def results_for(rows, method):
        by_document: dict[str, list[RetrievalResult]] = {}
        ordered = sorted(
            rows,
            key=lambda row: (row.document_id, -row.score, row.ordinal, row.chunk_id),
        )
        ranks: Counter = Counter()
        for row in ordered:
            ranks[row.document_id] += 1
            by_document.setdefault(row.document_id, []).append(
                RetrievalResult(
                    chunk=Chunk(
                        chunk_id=row.chunk_id,
                        document_version_id="",
                        text="",
                        section_id=None,
                        ordinal=row.ordinal,
                    ),
                    rank=ranks[row.document_id],
                    score=row.score,
                    method=method,
                )
            )
        return by_document

    dense_by_doc = results_for(dense_rows, "dense")
    lexical_by_doc = results_for(lexical_rows, "lexical")

    if single_document:
        document_id = next(iter(present_ids))
        fused = reciprocal_rank_fusion(
            lexical_by_doc.get(document_id, []),
            dense_by_doc.get(document_id, []),
        )[:top_k]
    else:
        seeds: list[RetrievalResult] = []
        for document_id in present_ids:
            seeds.extend(
                reciprocal_rank_fusion(
                    lexical_by_doc.get(document_id, []),
                    dense_by_doc.get(document_id, []),
                )[:per_document_cap]
            )
        # Fused scores are per-document RRF ranks, so comparing them
        # across documents is approximate — every document's rank-1
        # chunk ties. Issue #92's expanded golden set exposed the
        # ordinal-only tie-break putting an irrelevant document's
        # first chunk at the head of the evidence (and therefore the
        # generation prompt), ahead of the chunk that cleared the
        # gate. Break fused ties by dense score first, then the
        # deterministic ordinal/id tie-break.
        dense_by_chunk = {row.chunk_id: row.score for row in dense_rows}
        # Lexical seeds outside the dense cap have no score yet;
        # fetch theirs (bounded by seed count) so they do not sink
        # to -inf below irrelevant tied seeds (review, issue #92).
        missing_seed_scores = {
            result.chunk.chunk_id
            for result in seeds
            if result.chunk.chunk_id not in dense_by_chunk
        }
        if missing_seed_scores:
            dense_by_chunk.update(
                _dense_scores_for(
                    session, missing_seed_scores, query_vector, dialect_name
                )
            )
        ordered = sorted(
            seeds,
            key=lambda result: (
                -result.score,
                -dense_by_chunk.get(result.chunk.chunk_id, float("-inf")),
                result.chunk.ordinal,
                result.chunk.chunk_id,
            ),
        )
        fused = [
            RetrievalResult(
                chunk=result.chunk,
                rank=index,
                score=result.score,
                method=result.method,
                lexical_rank=result.lexical_rank,
                dense_rank=result.dense_rank,
            )
            for index, result in enumerate(ordered[:top_k], start=1)
        ]

    fetched = _fetch_chunks(
        session, {result.chunk.chunk_id for result in fused}
    )
    dense_scores = {row.chunk_id: row.score for row in dense_rows}
    missing_scores = {
        result.chunk.chunk_id
        for result in fused
        if result.chunk.chunk_id not in dense_scores
    }
    if missing_scores:
        dense_scores.update(
            _dense_scores_for(session, missing_scores, query_vector, dialect_name)
        )
    # Replace placeholders with fetched rows; a chunk deleted
    # between ranking and fetch is skipped, never a crash and never
    # cited from a stale placeholder.
    fused = [
        RetrievalResult(
            chunk=fetched[result.chunk.chunk_id][0],
            rank=result.rank,
            score=result.score,
            method=result.method,
            lexical_rank=result.lexical_rank,
            dense_rank=result.dense_rank,
        )
        for result in fused
        if result.chunk.chunk_id in fetched
    ]

    hits_list: list[EvidenceHit] = []
    for result in fused:
        _chunk, document_id = fetched[result.chunk.chunk_id]
        cite = citation_for(document_id)
        hits_list.append(
            EvidenceHit(
                result=result,
                document_id=cite[0],
                title=cite[1],
                filename=cite[2],
                dense_score=dense_scores.get(result.chunk.chunk_id),
            )
        )
    hits = tuple(hits_list)
    counts: dict[str, int] = {}
    titles: dict[str, str | None] = {}
    for hit in hits:
        counts[hit.document_id] = counts.get(hit.document_id, 0) + 1
        titles[hit.document_id] = hit.title
    coverage = tuple(
        CoverageEntry(
            document_id=doc_id,
            title=titles[doc_id],
            chunk_count=count,
        )
        for doc_id, count in sorted(
            counts.items(), key=lambda item: (-item[1], titles[item[0]] or item[0])
        )
    )
    return QueryOutcome(
        sufficient=True,
        reason=f"{len(hits)} chunk(s) cleared the evidence threshold.",
        hits=hits,
        best_dense_score=best_dense_score,
        coverage=coverage,
        kind="sufficient",
        searched_titles=searched_titles,
        closest_hit=hits[0] if hits else None,
        excluded_titles=excluded_titles,
    )
