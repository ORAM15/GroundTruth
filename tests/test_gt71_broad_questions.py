"""Issue #71: broad questions as labelled sub-questions.

A topic-scoped broad question ("what does this say about X?") must
not return one flat summary that silently samples part of the
corpus. It decomposes deterministically into one labelled
sub-question per document in scope, each with its own retrieval,
dense gate, generation and citation verification; a document with
no supporting evidence gets a server-written not-found section
(the model is never consulted for it), and the answer ends with an
explicit "what this does not cover" note. Specific questions keep
the single-answer path, topic-less questions keep guidance, a broad
question with zero evidence declines with the structured #69 shape,
and scope (#70) bounds which documents get sections at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_gt1_persistence import make_pdf_bytes
from test_gt2_retrieval import TopicEmbeddingProvider
from test_gt3_generation import FakeGenerationProvider

import groundtruth.api
from groundtruth.api.app import (
    app,
    get_embedding_provider,
    get_generation_provider,
    get_session_factory,
)
from groundtruth.evidence import jobs
from groundtruth.evidence.db import Base, ChunkEmbeddingRow
from groundtruth.generation.broad import MAX_BROAD_DOCUMENTS, detect_broad_question

ALPHA_PDF = make_pdf_bytes(
    [["GroundTruth stores uploaded documents as evidence."]]
)
BETA_PDF = make_pdf_bytes([["Evidence documents stores retrieval citations."]])
# Gamma covers a different topic entirely: no "evidence" vocabulary,
# so a broad question about evidence must section it as not found.
GAMMA_PDF = make_pdf_bytes(
    [["The zebra talks about banana smoothie recipe quantum."]]
)
BROAD = "What does this say about evidence?"


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt71.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    generation = FakeGenerationProvider()
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: TopicEmbeddingProvider()
    app.dependency_overrides[get_generation_provider] = lambda: generation
    with TestClient(app) as test_client:
        yield test_client, generation, factory
    app.dependency_overrides.clear()


def _upload(client, filename, pdf_bytes):
    response = client.post(
        "/api/v1/documents",
        files={"file": (filename, pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()["document_id"]


def _library(client):
    return {
        name: _upload(client, f"{name}.pdf", pdf)
        for name, pdf in (
            ("alpha", ALPHA_PDF),
            ("beta", BETA_PDF),
            ("gamma", GAMMA_PDF),
        )
    }


def _ask(client, question, **scope):
    return client.post("/api/v1/query", json={"question": question, **scope})


@pytest.mark.parametrize(
    "question,topic",
    [
        ("What does this say about Zorath?", "Zorath"),
        ("What do the documents say about retrieval and citations?",
         "retrieval and citations"),
        ("What does alpha say about evidence?", "evidence"),
        ("Tell me everything about deployment", "deployment"),
        ("Tell me about the Zorath vault", "Zorath vault"),
        ("Give me an overview of evidence", "evidence"),
        ("Summarize what the documents say about evidence", "evidence"),
        ("What is said about evidence?", "evidence"),
    ],
)
def test_broad_detection_matches_overview_shapes(question, topic):
    detected = detect_broad_question(question)
    assert detected is not None
    assert detected.topic == topic


@pytest.mark.parametrize(
    "question",
    [
        # Specific questions keep the single-answer path.
        "What is the Zorath calibration key?",
        "How does GroundTruth stores uploaded documents as evidence?",
        "What is the capital of France?",
        # Topic-less questions keep guidance, never broad sections.
        "What do the documents say about?",
        "Tell me everything",
        "Summarize everything",
        # Topic-less document references are guidance territory.
        "Tell me about this document",
        "Give me a summary of this document",
        "Tell me about the documents",
        "Give me an overview of the report",
        # Clause topics are specific questions in broad clothing.
        "What does this say about whether Zorath is safe?",
        "What does this say about how to reset the password?",
        # A topic too long to be an overview topic is a specific
        # question in broad clothing.
        (
            "What does this say about the one two three four five six "
            "seven eight nine ten eleven?"
        ),
    ],
)
def test_broad_detection_leaves_other_shapes_alone(question):
    assert detect_broad_question(question) is None


def test_broad_question_returns_labelled_cited_sections(client):
    """Acceptance shape: one sub-headed section per document, each
    answered section cited, the document without the topic sectioned
    as not found, and an explicit coverage note — never one flat
    summary."""
    test_client, generation, _factory = client
    ids = _library(test_client)

    body = _ask(test_client, BROAD).json()

    assert body["decision"] == "PARTIAL"
    broad = body["broad"]
    assert broad["topic"] == "evidence"
    sections = {section["title"]: section for section in broad["sections"]}
    assert set(sections) == {"alpha", "beta", "gamma"}
    for name in ("alpha", "beta"):
        section = sections[name]
        assert section["status"] == "answered"
        assert section["document_id"] == ids[name]
        assert section["sub_question"] == (
            f'What does "{name}" say about evidence?'
        )
        assert section["citations"], "answered section must cite"
        assert {item["document_id"] for item in section["citations"]} == {
            ids[name]
        }
    gamma = sections["gamma"]
    assert gamma["status"] == "not_found"
    assert gamma["citations"] == []
    assert "Not found in your documents" in gamma["text"]
    # The model was consulted only for the two supported documents,
    # never asked to summarise gamma.
    assert generation.calls == 2
    assert all("zebra" not in prompt for prompt in generation.prompts)
    # Coverage note names the gap explicitly.
    assert broad["coverage_note"].startswith("What this does not cover:")
    assert '"gamma"' in broad["coverage_note"]
    # The assembled answer keeps headings + note for copy-paste.
    assert '## What does "alpha" say about evidence?' in body["answer"]
    assert '## What does "gamma" say about evidence?' in body["answer"]
    assert "What this does not cover:" in body["answer"]
    # Scope header and evidence stay consistent with the sections.
    assert body["scope"]["label"] == "Searched: all documents"
    assert {item["document_id"] for item in body["evidence"]} <= {
        ids["alpha"],
        ids["beta"],
    }
    assert {item["document_id"] for item in body["citations"]} == {
        ids["alpha"],
        ids["beta"],
    }
    assert body["partial"]["not_found_parts"] == [
        'What does "gamma" say about evidence?'
    ]


def test_broad_question_all_documents_cover_topic(client):
    test_client, _generation, _factory = client
    ids = _library(test_client)

    body = _ask(
        test_client,
        BROAD,
        document_ids=[ids["alpha"], ids["beta"]],
    ).json()

    assert body["decision"] == "ANSWERED"
    assert body["partial"] is None
    assert [s["status"] for s in body["broad"]["sections"]] == [
        "answered",
        "answered",
    ]
    # The coverage boundary is stated even when nothing is missing.
    assert body["broad"]["coverage_note"].startswith(
        "What this does not cover:"
    )
    assert body["scope"]["label"] == "Searched: alpha, beta"


def test_scoped_broad_question_never_sections_unselected(client):
    """Scope is structural: an unselected document gets no section,
    no evidence, no citation, and never reaches a generation prompt,
    even though it covers the topic."""
    test_client, generation, _factory = client
    ids = _library(test_client)

    body = _ask(test_client, BROAD, document_ids=[ids["alpha"]]).json()

    assert body["decision"] == "ANSWERED"
    assert [s["title"] for s in body["broad"]["sections"]] == ["alpha"]
    assert {item["document_id"] for item in body["evidence"]} == {ids["alpha"]}
    assert {item["document_id"] for item in body["citations"]} == {ids["alpha"]}
    assert "beta" not in body["answer"]
    assert all("retrieval citations" not in p for p in generation.prompts)
    assert body["scope"]["label"] == "Searched: alpha"


def test_broad_question_with_zero_evidence_declines_structured(client):
    test_client, generation, _factory = client
    _library(test_client)

    # "quixotic" maps to a vector orthogonal to every chunk in the
    # test double, so no document can clear the dense gate.
    body = _ask(
        test_client, "What does this say about quixotic zebra quantum?"
    ).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert body["citations"] == []
    # Structured decline (#69) plus per-document not-found sections.
    assert body["decline"]["documents_in_scope"]
    assert body["decline"]["suggestions"]
    assert body["broad"]["topic"] == "quixotic zebra quantum"
    assert {s["status"] for s in body["broad"]["sections"]} == {"not_found"}
    assert body["broad"]["coverage_note"].startswith(
        "What this does not cover:"
    )
    assert generation.calls == 0, "declines never consult generation"


def test_specific_question_does_not_trigger_broad_path(client):
    test_client, _generation, _factory = client
    _library(test_client)

    body = _ask(
        test_client,
        "How does GroundTruth stores uploaded documents as evidence?",
    ).json()

    assert body["decision"] == "ANSWERED"
    assert body["broad"] is None
    assert "##" not in body["answer"]


def test_compound_question_keeps_partial_path_not_broad(client):
    test_client, _generation, _factory = client
    _library(test_client)

    body = _ask(
        test_client,
        "What does this say about evidence, and what is the banana "
        "smoothie recipe?",
    ).json()

    assert body["broad"] is None
    assert body["decision"] in {"ANSWERED", "PARTIAL"}


def test_unverified_section_is_withheld_not_shown(client):
    test_client, generation, _factory = client
    _library(test_client)
    generation.responder = "An uncited claim with no receipt at all."

    body = _ask(test_client, BROAD).json()

    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert "uncited claim" not in str(body["broad"]).lower()
    statuses = {s["title"]: s["status"] for s in body["broad"]["sections"]}
    assert statuses["alpha"] == "unverified"
    assert statuses["beta"] == "unverified"
    assert statuses["gamma"] == "not_found"
    assert "withheld" in body["broad"]["coverage_note"]


def test_broad_sections_are_capped_and_cap_is_disclosed(client):
    test_client, generation, _factory = client
    for index in range(MAX_BROAD_DOCUMENTS + 1):
        line = "Evidence documents stores retrieval page" + " evidence" * index
        _upload(test_client, f"doc{index}.pdf", make_pdf_bytes([[line + "."]]))

    body = _ask(test_client, BROAD).json()

    assert len(body["broad"]["sections"]) == MAX_BROAD_DOCUMENTS
    assert generation.calls <= MAX_BROAD_DOCUMENTS
    assert "1 more stored document was not sectioned" in (
        body["broad"]["coverage_note"]
    )
    assert body["decision"] == "PARTIAL"
    # The header must not claim all documents were searched.
    assert body["scope"]["all_documents"] is False


def test_broad_ui_markers_exist_in_script_and_styles():
    """Structural UI test (same pattern as the other UI tests):
    sub-headed sections + coverage note rendered via textContent,
    muted not-found sections, phone-safe wrapping."""
    static_dir = Path(groundtruth.api.__file__).parent / "static"
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")
    assert "function renderBroadSections(payload, turnId, byChunkId, evidenceIndex, evidenceByChunkId)" in js
    assert 'makeEl("h4", "broad-section-heading", section.sub_question)' in js
    assert '"What this does not cover"' in js
    assert "renderBroadSections(payload, turnId, byChunkId, evidenceIndex, evidenceByChunkId)" in js
    assert ".broad-sections {" in css
    assert ".broad-section-heading {" in css
    assert ".broad-section-not_found .broad-section-text" in css
    assert ".broad-coverage {" in css
    assert "word-break: break-word" in css


def test_named_subject_sections_only_that_document(client):
    test_client, _generation, _factory = client
    _library(test_client)

    body = _ask(test_client, "What does alpha say about evidence?").json()

    assert [s["title"] for s in body["broad"]["sections"]] == ["alpha"]
    assert body["scope"]["label"] == "Searched: alpha"


def test_person_subject_stays_on_normal_path(client):
    test_client, _generation, _factory = client
    _library(test_client)

    body = _ask(test_client, "What does Alice say about evidence?").json()

    assert body["broad"] is None


def test_unsearchable_document_is_not_reported_as_not_found(client):
    """A document with no embeddings was never searched: it must be
    named not-searched (and listed failed since #82), not given a
    section claiming evidence was looked for and not found."""
    test_client, _generation, factory = client
    ids = _library(test_client)
    session = factory()
    session.query(ChunkEmbeddingRow).filter(
        ChunkEmbeddingRow.chunk_id.startswith(ids["beta"])
    ).delete(synchronize_session=False)
    session.commit()
    session.close()

    body = _ask(test_client, BROAD).json()

    assert body["decision"] == "PARTIAL"
    sections = {s["title"]: s for s in body["broad"]["sections"]}
    assert "beta" not in sections
    assert "beta" in body["scope"]["excluded_documents"]
    assert "beta" not in body["scope"]["documents"]
    assert '"beta" could not be searched yet' in body["broad"]["coverage_note"]


def test_unscoped_broad_names_processing_document(client):
    """Library-wide broad sections must not silently omit a document
    still processing or claim all documents were searched."""
    test_client, _generation, factory = client
    ids = _library(test_client)
    jobs.create_ingestion_job(
        factory,
        document_id=ids["gamma"],
        version_id=f"{ids['gamma']}:v1",
        filename="gamma.pdf",
        chunks_total=1,
    )

    body = _ask(test_client, BROAD).json()

    assert body["decision"] == "PARTIAL"
    assert {s["title"] for s in body["broad"]["sections"]} == {"alpha", "beta"}
    assert body["scope"]["all_documents"] is False
    assert body["scope"]["excluded_documents"] == ["gamma"]
    assert "not searched yet: gamma" in body["scope"]["label"]
    assert '"gamma" could not be searched yet' in body["broad"]["coverage_note"]
