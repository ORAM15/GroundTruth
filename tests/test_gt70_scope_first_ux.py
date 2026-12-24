"""Issue #70: scope-first UX completion (multi-document selection).

The hard rule under test is a trust boundary, not a UI nicety: when
the user ticks a set of documents, retrieval, evidence, citations,
declines, partials and guidance must come from exactly that set —
never from an unselected document, even one that would win retrieval
unscoped. Unknown ids in a selection fail loudly (404) instead of
being dropped, an explicitly empty selection is rejected (422)
instead of widening to the whole library, and clearing the selection
restores library-wide search. Every response restates the searched
scope in its header data ("Searched: A, B" / "Searched: all
documents"), built server-side from what was actually searched.
"""

from __future__ import annotations

import json
import re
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
from groundtruth.evidence.db import Base

RELEVANT = "How does GroundTruth stores uploaded documents as evidence?"
ABSENT = "What is the recipe for a quantum banana smoothie?"
TOPICLESS = "What do the documents say about?"
CHUNK_ID_PATTERN = re.compile(r"[0-9a-f]{32}:v1:chunk:\d+|:v1:chunk:\d+")

ALPHA_PDF = make_pdf_bytes(
    [["GroundTruth stores uploaded documents as evidence."]]
)
BETA_PDF = make_pdf_bytes(
    [["Citations keep page number evidence documents stores retrieval."]]
)
# Gamma is the document that would win unscoped: many chunks made of
# exactly the question's vocabulary, plus a unique marker word so a
# leak into evidence or the generation prompt is directly assertable.
GAMMA_LINE = (
    "GroundTruth stores uploaded documents evidence gammaunique "
    "GroundTruth stores uploaded documents evidence."
)
GAMMA_PDF = make_pdf_bytes([[GAMMA_LINE] for _ in range(6)])


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt70.db")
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
    return response.json()


def _library(client):
    """Upload alpha/beta/gamma; return their document ids by title."""
    ids = {}
    for filename, pdf in (
        ("alpha.pdf", ALPHA_PDF),
        ("beta.pdf", BETA_PDF),
        ("gamma.pdf", GAMMA_PDF),
    ):
        ids[filename.removesuffix(".pdf")] = _upload(client, filename, pdf)[
            "document_id"
        ]
    return ids


def _ask(client, question, **scope):
    return client.post("/api/v1/query", json={"question": question, **scope})


def test_multi_doc_selection_never_cites_unselected_document(client):
    """The acceptance shape: gamma would be in the unscoped evidence;
    ticking alpha+beta must exclude it from evidence, citations, the
    generation prompt and the scope header — and the header names
    exactly the two ticked documents."""
    test_client, generation, _factory = client
    ids = _library(test_client)

    unscoped = _ask(test_client, RELEVANT).json()
    assert unscoped["decision"] == "ANSWERED"
    assert ids["gamma"] in {item["document_id"] for item in unscoped["evidence"]}
    assert unscoped["scope"]["all_documents"] is True
    assert unscoped["scope"]["label"] == "Searched: all documents"
    assert set(unscoped["scope"]["documents"]) == {"alpha", "beta", "gamma"}

    scoped = _ask(
        test_client, RELEVANT, document_ids=[ids["alpha"], ids["beta"]]
    ).json()
    assert scoped["decision"] == "ANSWERED"
    assert {item["document_id"] for item in scoped["evidence"]} == {
        ids["alpha"],
        ids["beta"],
    }
    assert scoped["citations"], "scoped answer must cite"
    assert {item["document_id"] for item in scoped["citations"]} <= {
        ids["alpha"],
        ids["beta"],
    }
    assert "gamma" not in scoped["answer"]
    assert "gammaunique" not in generation.prompts[-1]
    assert scoped["scope"] == {
        "documents": ["alpha", "beta"],
        "all_documents": False,
        "label": "Searched: alpha, beta",
        "excluded_documents": [],
        "truncated": False,
    }
    # Coverage can only name selected documents too.
    assert {entry["document_id"] for entry in scoped["coverage"]} <= {
        ids["alpha"],
        ids["beta"],
    }


def test_clearing_selection_restores_library_wide_search(client):
    """Scope is per-question state: after a scoped question, an
    unscoped one (what the all-documents toggle sends) searches the
    whole library again, gamma included."""
    test_client, _generation, _factory = client
    ids = _library(test_client)
    scoped = _ask(test_client, RELEVANT, document_ids=[ids["alpha"]]).json()
    assert {item["document_id"] for item in scoped["evidence"]} == {ids["alpha"]}
    assert scoped["scope"]["label"] == "Searched: alpha"

    cleared = _ask(test_client, RELEVANT).json()
    assert cleared["decision"] == "ANSWERED"
    assert ids["gamma"] in {item["document_id"] for item in cleared["evidence"]}
    assert cleared["scope"]["label"] == "Searched: all documents"


def test_unknown_id_in_selection_fails_loudly(client):
    """An unknown id among valid ones is a 404, never silently
    dropped to search the rest, and generation is never consulted."""
    test_client, generation, _factory = client
    ids = _library(test_client)
    calls_before = generation.calls
    response = _ask(
        test_client, RELEVANT, document_ids=[ids["alpha"], "no-such-document"]
    )
    assert response.status_code == 404
    assert "no-such-document" in response.json()["detail"]
    assert generation.calls == calls_before


def test_empty_selection_is_rejected_not_widened(client):
    """document_ids=[] means "selected nothing" — rejecting it (422)
    is the only safe reading; treating it as all documents would
    silently widen the scope the user asked for."""
    test_client, _generation, _factory = client
    _library(test_client)
    response = _ask(test_client, RELEVANT, document_ids=[])
    assert response.status_code == 422


def test_legacy_document_id_and_duplicates_union(client):
    """Back-compat: the #65 single-document field still works alone,
    unions with document_ids when both are sent, and duplicate ids
    in the selection collapse instead of double-counting the header."""
    test_client, _generation, _factory = client
    ids = _library(test_client)

    single = _ask(test_client, RELEVANT, document_id=ids["beta"]).json()
    assert {item["document_id"] for item in single["evidence"]} == {ids["beta"]}
    assert single["scope"]["label"] == "Searched: beta"

    union = _ask(
        test_client,
        RELEVANT,
        document_ids=[ids["alpha"], ids["alpha"]],
        document_id=ids["beta"],
    ).json()
    assert {item["document_id"] for item in union["evidence"]} == {
        ids["alpha"],
        ids["beta"],
    }
    assert union["scope"]["documents"] == ["alpha", "beta"]
    assert union["scope"]["label"] == "Searched: alpha, beta"


def test_scoped_decline_header_matches_documents_in_scope(client):
    """A decline under a multi-doc scope names exactly the ticked
    documents, header and documents_in_scope identical, closest
    passage from inside the scope, no internals leaked."""
    test_client, generation, _factory = client
    ids = _library(test_client)
    body = _ask(
        test_client, ABSENT, document_ids=[ids["alpha"], ids["beta"]]
    ).json()
    assert body["decision"] == "ABSTAIN"
    assert generation.calls == 0
    assert body["decline"]["documents_in_scope"] == ["alpha", "beta"]
    assert body["scope"]["documents"] == body["decline"]["documents_in_scope"]
    assert body["scope"]["label"] == "Searched: alpha, beta"
    assert body["scope"]["all_documents"] is False
    if body["decline"]["closest"] is not None:
        assert body["decline"]["closest"]["title"] in {"alpha", "beta"}
    user_facing = json.dumps(
        {"scope": body["scope"], "decline": body["decline"]}
    )
    assert CHUNK_ID_PATTERN.search(user_facing) is None
    assert "gamma" not in user_facing


def test_scoped_partial_keeps_scope_boundary(client):
    """Half-answerable under a scope: the supported part is answered
    from the ticked set only, the rest is labelled not found, and
    the header still names the ticked set."""
    test_client, generation, _factory = client
    ids = _library(test_client)
    question = f"{RELEVANT[:-1]} and what is the zebra recipe?"
    body = _ask(
        test_client, question, document_ids=[ids["alpha"], ids["beta"]]
    ).json()
    assert body["decision"] == "PARTIAL"
    assert {item["document_id"] for item in body["citations"]} <= {
        ids["alpha"],
        ids["beta"],
    }
    assert ids["gamma"] not in {item["document_id"] for item in body["evidence"]}
    assert "gammaunique" not in generation.prompts[-1]
    assert "Not found in your documents" in body["answer"]
    assert body["scope"]["label"] == "Searched: alpha, beta"


def test_scoped_guidance_names_only_selected_documents(client):
    test_client, _generation, _factory = client
    ids = _library(test_client)
    body = _ask(
        test_client, TOPICLESS, document_ids=[ids["beta"], ids["alpha"]]
    ).json()
    assert body["decision"] == "GUIDANCE"
    # Selection order is preserved in guidance and header alike.
    assert body["guidance"]["documents"] == ["beta", "alpha"]
    assert body["scope"]["documents"] == ["beta", "alpha"]
    assert body["scope"]["label"] == "Searched: beta, alpha"

    unscoped = _ask(test_client, TOPICLESS).json()
    assert unscoped["decision"] == "GUIDANCE"
    assert unscoped["scope"]["label"] == "Searched: all documents"
    assert set(unscoped["scope"]["documents"]) == {"alpha", "beta", "gamma"}


def test_selected_processing_document_is_not_claimed_as_searched(client):
    """Honesty edge: a ticked document still processing contributed
    no corpus, so the header must not claim it was searched — the
    answer comes from the searchable ticked document only."""
    test_client, _generation, factory = client
    ids = _library(test_client)
    jobs.create_ingestion_job(
        factory,
        document_id=ids["beta"],
        version_id=f"{ids['beta']}:v1",
        filename="beta.pdf",
        chunks_total=1,
    )
    body = _ask(
        test_client, RELEVANT, document_ids=[ids["alpha"], ids["beta"]]
    ).json()
    assert body["decision"] == "ANSWERED"
    assert {item["document_id"] for item in body["evidence"]} == {ids["alpha"]}
    assert body["scope"]["documents"] == ["alpha"]
    # The ticked-but-processing document is named as not searched,
    # never silently dropped from the header.
    assert body["scope"]["excluded_documents"] == ["beta"]
    assert body["scope"]["label"] == "Searched: alpha (not searched yet: beta)"


def test_scope_ui_markers_exist_in_page_script_and_styles():
    """Structural UI test (same pattern as the other UI tests):
    selection chips with real checkboxes, the all-documents toggle,
    the always-visible scope bar, document_ids sent with the
    question, and the server scope header rendered via textContent."""
    static_dir = Path(groundtruth.api.__file__).parent / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")
    for element_id in (
        "all-documents-toggle",
        "scope-summary",
        "query-scope",
        "query-scope-text",
        "clear-scope",
    ):
        assert f'id="{element_id}"' in html, element_id
    assert "Tick documents to search only those" in html
    assert "const selectedDocuments = new Map();" in js
    assert "function toggleDocumentSelection(doc)" in js
    assert "function clearScope()" in js
    assert 'checkbox.type = "checkbox";' in js
    assert "queryBody.document_ids = Array.from(selectedDocuments.keys());" in js
    assert '$("all-documents-toggle").addEventListener("click", clearScope);' in js
    assert "function renderScopeHeader(payload)" in js
    assert 'makeEl("p", "scope-header", payload.scope.label)' in js
    assert ".doc-card-selected {" in css
    assert ".doc-select-chip {" in css
    assert ".scope-toggle {" in css
    assert ".scope-header {" in css
    # Phone width: the scope bar wraps instead of squeezing names.
    assert ".query-scope { flex-wrap: wrap; }" in css
    assert "const MAX_SELECTED_DOCUMENTS = 100;" in js
    assert "if (err.status === 404 || err.status === 422) refreshDocuments();" in js


def test_empty_store_header_does_not_claim_a_search(client):
    """Nothing stored = nothing searched; the header must not say
    "Searched: all documents" above an empty-store decline."""
    test_client, _generation, _factory = client
    body = _ask(test_client, RELEVANT).json()
    assert body["decision"] == "ABSTAIN"
    assert body["scope"]["documents"] == []
    assert body["scope"]["label"] == "Searched: nothing yet"


def test_processing_only_selection_header_says_not_searched_yet(client):
    test_client, _generation, factory = client
    ids = _library(test_client)
    jobs.create_ingestion_job(
        factory,
        document_id=ids["beta"],
        version_id=f"{ids['beta']}:v1",
        filename="beta.pdf",
        chunks_total=1,
    )
    body = _ask(test_client, RELEVANT, document_ids=[ids["beta"]]).json()
    assert body["decision"] == "ABSTAIN"
    assert body["scope"]["label"] == "Not searched yet: beta"
    assert body["scope"]["excluded_documents"] == ["beta"]
    assert body["decline"]["documents_in_scope"] == ["beta"]


def test_cap_does_not_shrink_single_searchable_selection(client):
    """Gamma alone vs gamma+processing-beta: identical searchable
    scope, so identical evidence count — the per-document cap must
    not halve it. Gamma+beta (both searchable) shares top_k."""
    test_client, _generation, factory = client
    ids = _library(test_client)
    alone = _ask(test_client, RELEVANT, document_ids=[ids["gamma"]]).json()
    assert len(alone["evidence"]) == 6

    jobs.create_ingestion_job(
        factory,
        document_id=ids["beta"],
        version_id=f"{ids['beta']}:v1",
        filename="beta.pdf",
        chunks_total=1,
    )
    mixed = _ask(
        test_client, RELEVANT, document_ids=[ids["gamma"], ids["beta"]]
    ).json()
    assert len(mixed["evidence"]) == len(alone["evidence"])
    assert {item["document_id"] for item in mixed["evidence"]} == {ids["gamma"]}


def test_guidance_redacts_internal_id_shaped_titles(client):
    """A title carrying a chunk-id shape / long hex must not echo
    verbatim in guidance documents, examples, or the scope header."""
    test_client, _generation, _factory = client
    weird = "Report " + "a" * 32 + ":v1:chunk:3 " + "b" * 40 + ".pdf"
    _upload(test_client, weird, ALPHA_PDF)
    body = _ask(test_client, TOPICLESS).json()
    assert body["decision"] == "GUIDANCE"
    user_facing = json.dumps(
        {"guidance": body["guidance"], "scope": body["scope"]}
    )
    assert CHUNK_ID_PATTERN.search(user_facing) is None
    assert "a" * 32 not in user_facing
    assert "b" * 40 not in user_facing


def test_scoped_guidance_message_counts_the_selection(client):
    test_client, _generation, _factory = client
    ids = _library(test_client)
    body = _ask(
        test_client, TOPICLESS, document_ids=[ids["alpha"], ids["beta"]]
    ).json()
    assert "your selection holds 2 stored documents" in body["message"]
    assert "library holds" not in body["message"]


def test_whitespace_title_gets_a_readable_header(client):
    test_client, _generation, _factory = client
    stored = _upload(test_client, "   .pdf", ALPHA_PDF)
    body = _ask(
        test_client, RELEVANT, document_ids=[stored["document_id"]]
    ).json()
    assert body["decision"] == "ANSWERED"
    assert body["scope"]["documents"] == ["Untitled document"]
    assert body["scope"]["label"] == "Searched: Untitled document"


def test_service_boundary_rejects_empty_or_string_scope(client):
    """The widening the API 422 prevents must not exist one layer
    down: search(document_ids=[]) raises instead of searching all."""
    _test_client, _generation, factory = client
    from groundtruth.retrieval import service as retrieval_service

    provider = TopicEmbeddingProvider()
    with pytest.raises(ValueError):
        retrieval_service.search(factory, provider, RELEVANT, document_ids=[])
    with pytest.raises(ValueError):
        retrieval_service.search(factory, provider, RELEVANT, document_ids="abc")
    with pytest.raises(ValueError):
        retrieval_service.search(factory, provider, RELEVANT, document_id="")
