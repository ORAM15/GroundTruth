"""Issue #88: query paths must fetch bounded rows/columns.

The Neon free allowance (5 GB/month public network transfer) was
exhausted because every search loaded every chunk and every
3072-dimension embedding and filtered scope in Python afterwards.
These tests pin the replacement discipline with a SQL spy: scope
filtering in WHERE clauses, ranking rows bounded by per-document
caps, chunk text fetched only for candidates, and the duplicate
``canonical_embedding_text`` column never selected on query paths.
Postgres/pgvector SQL is compile-checked (no live Postgres in CI);
the SQLite fallback path is exercised end to end.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from groundtruth.domain.models import Chunk, Document, DocumentVersion
from groundtruth.evidence import store
from groundtruth.evidence.db import Base, ChunkEmbeddingRow
from groundtruth.retrieval import service
from groundtruth.retrieval.lexical import LexicalRetriever


class FixedProvider:
    """Query vector aligned with the seeded 'relevant' chunks."""

    def __init__(self, vector=(1.0, 0.0, 0.0, 0.0)):
        self.vector = list(vector)

    def embed(self, texts):
        return [list(self.vector) for _ in texts]


def _seed(factory, doc_id, texts, vectors=None):
    version_id = f"{doc_id}:v1"
    chunks = tuple(
        Chunk(
            chunk_id=f"{version_id}:chunk:{index}",
            document_version_id=version_id,
            text=text,
            section_id=None,
            ordinal=index,
            page_start=1,
            page_end=1,
        )
        for index, text in enumerate(texts, start=1)
    )
    document = Document(
        document_id=doc_id,
        title=doc_id,
        source_type="pdf",
        source_uri=f"{doc_id}.pdf",
        created_at=datetime(2026, 12, 28),
        metadata={"filename": f"{doc_id}.pdf"},
    )
    version = DocumentVersion(
        version_id=version_id,
        document_id=doc_id,
        version_label="v1",
        source_uri=f"{doc_id}.pdf",
        content_hash=f"hash-{doc_id}",
        chunks=chunks,
    )
    if vectors is None:
        vectors = [[1.0, 0.0, 0.0, 0.0]] * len(texts)
    store.persist_document(factory, document, version, embeddings=vectors)
    return chunks


@pytest.fixture()
def library(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt88.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    # One huge unselected document, one small selected one.
    _seed(factory, "big", [f"harbour ledger entry {i} tide cargo" for i in range(200)])
    _seed(
        factory,
        "small",
        [
            "the zorath calibration key is amber",
            "vault opens only at dawn",
            "unrelated harbour notes",
        ],
    )
    return engine, factory


class SqlSpy:
    def __init__(self, engine):
        self.statements: list[tuple[str, tuple]] = []

        @event.listens_for(engine, "before_cursor_execute")
        def _capture(conn, cursor, statement, parameters, context, executemany):
            self.statements.append((statement, tuple(parameters or ())))

        self._listener = _capture

    def selecting(self, fragment):
        return [
            (statement, params)
            for statement, params in self.statements
            if fragment in statement
        ]


def test_scoped_search_never_reads_unselected_document(library):
    engine, factory = library
    spy = SqlSpy(engine)
    outcome = service.search(
        factory,
        FixedProvider(),
        "zorath calibration key",
        top_k=10,
        document_ids=["small"],
    )
    assert outcome.sufficient
    assert {hit.document_id for hit in outcome.hits} == {"small"}

    # The duplicate canonical text column is never shipped.
    assert not spy.selecting("canonical_embedding_text")
    # Every statement touching chunks/embeddings is filtered; none is
    # a bare full-table load like the pre-#88 corpus fetch.
    for statement, _params in spy.statements:
        lowered = statement.lower()
        if "from chunks" in lowered or "from chunk_embeddings" in lowered:
            assert "where" in lowered, statement
    # Chunk text is fetched only for final hits (<= top_k), never
    # for the 200-chunk unselected document.
    text_fetches = [
        params
        for statement, params in spy.statements
        if "chunks.text" in statement and "chunks.id in" in statement.lower()
    ]
    assert text_fetches, "expected a bounded candidate text fetch"
    for params in text_fetches:
        assert len(params) <= 10
        assert all("small" in str(param) for param in params)
    # Embedding vectors (SQLite fallback) are read only for the
    # scoped document: the filter parameter names it, never 'big'.
    vector_fetches = spy.selecting("chunk_embeddings.vector")
    assert vector_fetches
    for _statement, params in vector_fetches:
        assert "small" in params
        assert "big" not in params


def test_unscoped_search_candidate_fetch_is_cap_bounded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt88b.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    for doc in range(5):
        _seed(
            factory,
            f"doc{doc}",
            [f"zorath harbour entry {doc}-{i}" for i in range(50)],
        )
    spy = SqlSpy(engine)
    outcome = service.search(factory, FixedProvider(), "zorath harbour", top_k=10)
    assert outcome.sufficient
    assert len(outcome.hits) <= 10
    # Final-hit texts <= top_k, out of 250 chunks in 5 documents:
    # the bound does not grow with document count.
    text_fetches = [
        params
        for statement, params in spy.statements
        if "chunks.text" in statement and "chunks.id in" in statement.lower()
    ]
    assert text_fetches
    for params in text_fetches:
        assert len(params) <= 10
    assert not spy.selecting("canonical_embedding_text")


def test_lexical_sql_matches_python_retriever_exactly(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt88c.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    texts = [
        "zorath zorath zorath harbour",
        "zorath harbour harbour",
        "well-known zorath well-known",
        "nothing relevant here",
        "harbour",
    ]
    chunks = _seed(factory, "lex", texts)
    question = "zorath zorath harbour well-known"
    expected = LexicalRetriever(chunks).retrieve(question, top_k=10)
    session = factory()
    try:
        rows = service._lexical_ranked(session, {"lex"}, question, 10)
    finally:
        session.close()
    assert [(row.chunk_id, row.score) for row in rows] == [
        (result.chunk.chunk_id, result.score) for result in expected
    ]


def test_gate_and_closest_hit_unchanged(library):
    _engine, factory = library
    outcome = service.search(
        factory,
        FixedProvider(vector=(0.0, 1.0, 0.0, 0.0)),
        "zorath calibration key",
        top_k=10,
        document_ids=["small"],
    )
    assert not outcome.sufficient
    assert outcome.kind == "weak_evidence"
    assert outcome.best_dense_score == 0.0
    assert outcome.closest_hit is not None
    assert outcome.closest_hit.document_id == "small"


def test_zero_query_vector_abstains_not_passes(library):
    _engine, factory = library
    outcome = service.search(
        factory,
        FixedProvider(vector=(0.0, 0.0, 0.0, 0.0)),
        "zorath calibration key",
        document_ids=["small"],
    )
    assert not outcome.sufficient
    assert outcome.best_dense_score == 0.0


def test_duplicate_embedding_collapses_to_minimum_score(library):
    _engine, factory = library
    session = factory()
    try:
        session.add(
            ChunkEmbeddingRow(
                chunk_id="small:v1:chunk:1",
                model_provider="test",
                model_name="test",
                representation_version="REP-01",
                dimensions=4,
                vector=[0.0, 1.0, 0.0, 0.0],
            )
        )
        session.commit()
    finally:
        session.close()
    outcome = service.search(
        factory,
        FixedProvider(),
        "zorath calibration key",
        document_ids=["small"],
    )
    scores = {
        hit.result.chunk.chunk_id: hit.dense_score for hit in outcome.hits
    }
    # The duplicated chunk is judged by its worse vector, never the
    # better one; other chunks still clear the gate.
    if "small:v1:chunk:1" in scores:
        assert scores["small:v1:chunk:1"] == 0.0


def test_dimension_mismatch_still_fails_loudly(library):
    _engine, factory = library
    with pytest.raises(ValueError, match="dimensions must match"):
        service.search(
            factory,
            FixedProvider(vector=(1.0, 0.0)),
            "zorath",
            document_ids=["small"],
        )


def test_postgres_dense_query_is_bounded_and_vector_free():
    """Compile-check the production path: pgvector computes cosine
    inside Postgres, rows are cap-bounded with LIMIT, and no vector
    or chunk-text column is in the outer select list."""
    query = service._ranked_query(
        service._dense_score_expr([0.1] * 3072),
        {"doc-a", "doc-b"},
        3,
        join_embeddings=True,
    )
    compiled = str(
        query.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": False},
        )
    )
    assert "<=>" in compiled  # pgvector cosine distance, in-database
    assert "row_number()" in compiled.lower()
    assert "LIMIT" in compiled
    assert "canonical_embedding_text" not in compiled
    outer_select = compiled.split("FROM (", 1)[0]
    assert "vector" not in outer_select
    assert "text" not in outer_select


def test_list_documents_ships_no_chunk_content(library):
    engine, factory = library
    spy = SqlSpy(engine)
    summaries = store.list_documents(factory)
    assert {summary.document_id for summary in summaries} == {"big", "small"}
    assert not spy.selecting("canonical_embedding_text")
    assert not spy.selecting("chunk_embeddings.vector")
    assert not spy.selecting("chunks.text")


def test_lexical_non_ascii_case_folding_divergence_is_documented(tmp_path):
    """SQLite lower() is ASCII-only, Python's is Unicode: the SQL
    lexical score can undercount non-ASCII uppercase. Pinned here
    so the divergence is a known, stated limit (lexical ranking
    only; the dense gate is unaffected), not a silent surprise."""
    engine = create_engine(f"sqlite:///{tmp_path}/gt88d.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    chunks = _seed(factory, "uni", ["CAFÉ ZORATH harbour"])
    question = "café zorath"
    python_score = LexicalRetriever(chunks).retrieve(question, top_k=10)[0].score
    session = factory()
    try:
        rows = service._lexical_ranked(session, {"uni"}, question, 10)
    finally:
        session.close()
    assert python_score == 2
    assert rows[0].score == 1  # É not folded by SQLite lower()


def test_non_finite_query_vector_fails_loudly(library):
    _engine, factory = library
    with pytest.raises(ValueError, match="non-finite"):
        service.search(
            factory,
            FixedProvider(vector=(float("nan"), 0.0, 0.0, 0.0)),
            "zorath",
            document_ids=["small"],
        )


def test_non_finite_threshold_env_falls_back(monkeypatch):
    monkeypatch.setenv("GT_MIN_EVIDENCE_SCORE", "nan")
    assert service.min_evidence_score() == service.DEFAULT_MIN_EVIDENCE_SCORE
