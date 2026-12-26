"""Issue #69: structured declines + partial answers.

A decline must say what was searched, show the closest passage that
was not enough, and offer narrower questions — in plain words, with
no chunk ids or scores. A half-answerable compound question must
answer the supported part with verified self-contained citations and
label the rest "not found in your documents"; the unsupported part is
never sent to generation. Existing abstention/citation gates are
unchanged, which the verification-failure and malformed-marker tests
pin.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_gt2_retrieval import TopicEmbeddingProvider, cite_first_block
from test_gt3_generation import FakeGenerationProvider, ask, upload

from groundtruth.api.app import (
    app,
    get_embedding_provider,
    get_generation_provider,
    get_session_factory,
)
from groundtruth.evaluation.e2e_metrics import compute_end_to_end_metrics, score_case
from groundtruth.evidence.db import Base
from groundtruth.generation.declines import (
    extract_not_found_parts,
    narrower_questions,
    sanitize_not_found_labels,
    split_question_parts,
)
from groundtruth.generation.prompt import EvidencePassage, build_grounded_prompt

CHUNK_ID_PATTERN = re.compile(r"[0-9a-f]{32}:v1:chunk:\d+|:v1:chunk:\d+")

RELEVANT = "How does GroundTruth stores uploaded documents as evidence?"
ABSENT = "What is the recipe for a quantum banana smoothie?"


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt69.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    generation = FakeGenerationProvider()
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: TopicEmbeddingProvider()
    app.dependency_overrides[get_generation_provider] = lambda: generation
    with TestClient(app) as test_client:
        yield test_client, generation
    app.dependency_overrides.clear()


def _assert_no_internals(payload: dict) -> None:
    """Message + decline/partial payloads carry no chunk ids/scores."""
    user_facing = json.dumps(
        {
            "message": payload["message"],
            "decline": payload["decline"],
            "partial": payload["partial"],
        }
    )
    assert CHUNK_ID_PATTERN.search(user_facing) is None
    assert "dense" not in user_facing.lower()
    assert "threshold" not in user_facing.lower()


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_split_compound_questions_conservatively():
    assert split_question_parts(f"{RELEVANT[:-1]} and what is the zebra recipe?") == [
        RELEVANT,
        "What is the zebra recipe?",
    ]
    assert split_question_parts(f"{RELEVANT} {ABSENT}") == [RELEVANT, ABSENT]
    # "retrieval and citations" is one topic, not two questions.
    single = "What does the document say about retrieval and citations?"
    assert split_question_parts(single) == [single]
    assert split_question_parts(RELEVANT) == [RELEVANT]
    assert split_question_parts("What is X here? And what is Y there?") == [
        "What is X here?",
        "What is Y there?",
    ]


def test_extract_not_found_parts_only_trailing_and_validated():
    split = extract_not_found_parts(
        "Supported part.\n\nNot found in your documents: the zebra recipe"
    )
    assert split.valid and split.body == "Supported part."
    assert split.not_found == ("the zebra recipe",)
    # Mid-answer prose is not a server label.
    mid = extract_not_found_parts(
        "Not found in your documents: x\nMore prose follows."
    )
    assert mid.not_found == ()
    # A citation marker on a not-found line is malformed.
    bad = extract_not_found_parts(
        "Supported.\nNot found in your documents: x [abc:v1:chunk:1]"
    )
    assert not bad.valid


def test_narrower_questions_are_templates_from_user_words_and_titles():
    suggestions = narrower_questions(ABSENT, ["notes"])
    assert 2 <= len(suggestions) <= 3
    assert all('"notes"' in suggestion for suggestion in suggestions)
    assert any("banana" in suggestion for suggestion in suggestions)
    assert len(narrower_questions(RELEVANT, [])) == 2


def test_prompt_teaches_not_found_line():
    prompt = build_grounded_prompt(
        "What are X and Y?",
        [EvidencePassage(chunk_id="doc:v1:chunk:1", text="X is here.")],
    )
    assert "Not found in your documents:" in prompt


# ---------------------------------------------------------------------------
# Structured declines
# ---------------------------------------------------------------------------


def test_absent_fact_returns_structured_decline(client):
    test_client, generation = client
    upload(test_client)
    body = ask(test_client, ABSENT).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert body["evidence"] == []
    assert generation.calls == 0  # declines never call generation
    decline = body["decline"]
    assert decline["documents_in_scope"] == ["notes"]
    assert decline["closest"]["title"] == "notes"
    assert decline["closest"]["page_start"] in (1, 2)
    assert decline["closest"]["snippet"]
    assert 2 <= len(decline["suggestions"]) <= 3
    assert "won't guess" in body["message"]
    _assert_no_internals(body)


def test_empty_store_decline_is_structured(client):
    test_client, generation = client
    body = ask(test_client, RELEVANT).json()
    assert body["decision"] == "ABSTAIN"
    assert "empty" in body["message"]
    assert body["decline"]["documents_in_scope"] == []
    assert body["decline"]["closest"] is None
    assert len(body["decline"]["suggestions"]) == 2
    assert generation.calls == 0
    _assert_no_internals(body)


def test_scoped_decline_names_the_scoped_document(client):
    test_client, _generation = client
    stored = upload(test_client)
    response = test_client.post(
        "/api/v1/query",
        json={"question": ABSENT, "document_id": stored["document_id"]},
    )
    body = response.json()
    assert body["decision"] == "ABSTAIN"
    assert body["decline"]["documents_in_scope"] == ["notes"]
    _assert_no_internals(body)


def test_verification_failure_decline_is_structured(client):
    test_client, generation = client
    upload(test_client)
    generation.responder = "Summary citing things [deadbeef:v1:chunk:99]."
    body = ask(test_client, RELEVANT).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert "could not be verified" in body["message"]
    assert body["decline"]["documents_in_scope"] == ["notes"]
    # Post-generation declines show no passage: the evidence cleared
    # the gate, so labelling it "not enough" would be false, and
    # showing it would undercut withholding the unverified draft.
    assert body["decline"]["closest"] is None
    assert 2 <= len(body["decline"]["suggestions"]) <= 3
    assert "deadbeef" not in json.dumps(body["decline"])
    _assert_no_internals(body)


# ---------------------------------------------------------------------------
# Partial answers
# ---------------------------------------------------------------------------


def test_half_answerable_compound_question_is_partial(client):
    test_client, generation = client
    upload(test_client)
    question = f"{RELEVANT[:-1]} and what is the recipe for a quantum banana smoothie?"
    body = ask(test_client, question).json()
    assert body["decision"] == "PARTIAL"
    assert body["citations"], "supported part must carry verified citations"
    assert 'notes, p.1: "' in body["answer"]
    assert "Not found in your documents:" in body["answer"]
    assert "banana" in body["answer"].split("Not found in your documents:")[1]
    assert body["partial"]["answered_parts"] == [RELEVANT]
    assert len(body["partial"]["not_found_parts"]) == 1
    assert "banana" in body["partial"]["not_found_parts"][0]
    # The unsupported part was never asked of the model.
    assert generation.calls == 1
    assert "banana" not in generation.prompts[0]
    _assert_no_internals(body)


def test_half_answerable_unsupported_part_first_is_partial(client):
    test_client, generation = client
    upload(test_client)
    question = (
        "What is the recipe for a quantum banana smoothie, and "
        "how does GroundTruth stores uploaded documents as evidence?"
    )
    body = ask(test_client, question).json()
    assert body["decision"] == "PARTIAL"
    assert body["citations"]
    assert "Not found in your documents:" in body["answer"]
    assert "banana" not in generation.prompts[0]


def test_both_parts_unsupported_declines_without_generation(client):
    test_client, generation = client
    upload(test_client)
    question = f"{ABSENT[:-1]} and what is the quantum zebra recipe?"
    body = ask(test_client, question).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert body["decline"]["documents_in_scope"] == ["notes"]
    assert generation.calls == 0
    _assert_no_internals(body)


def test_single_clause_not_found_line_makes_partial(client):
    test_client, generation = client
    upload(test_client)

    def responder(prompt: str) -> str:
        return (
            cite_first_block(prompt)
            + "\n\nNot found in your documents: the zebra recipe"
        )

    generation.responder = responder
    body = ask(
        test_client,
        ("How does GroundTruth stores uploaded documents as evidence "
        "about zebra recipe?"),
    ).json()
    assert body["decision"] == "PARTIAL"
    assert body["citations"]
    assert body["partial"]["not_found_parts"] == ["the zebra recipe"]
    assert body["partial"]["answered_parts"] == [
        "the supported part of your question"
    ]
    assert body["answer"].endswith(
        "Not found in your documents: the zebra recipe"
    )


def test_not_found_only_draft_declines(client):
    test_client, generation = client
    upload(test_client)
    generation.responder = "Not found in your documents: the zebra recipe"
    body = ask(test_client, RELEVANT).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    # Issue #84: evidence WAS found; the draft was unsupported.
    assert "no answer could be supported" in body["message"]
    assert body["decline"]["documents_in_scope"] == ["notes"]
    _assert_no_internals(body)


def test_malformed_not_found_line_withholds_draft(client):
    test_client, generation = client
    upload(test_client)

    def responder(prompt: str) -> str:
        return (
            cite_first_block(prompt)
            + "\n\nNot found in your documents: x [deadbeef:v1:chunk:99]"
        )

    generation.responder = responder
    body = ask(test_client, RELEVANT).json()
    assert body["decision"] == "ABSTAIN"
    assert body["answer"] is None
    assert "deadbeef" not in body["message"]
    assert "deadbeef" not in json.dumps(body["decline"])


# ---------------------------------------------------------------------------
# UI structure (same pattern as the other UI tests)
# ---------------------------------------------------------------------------


def test_ui_renders_decline_card_and_partial_label():
    static_dir = Path("src/groundtruth/api/static")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")
    assert 'payload.decision === "PARTIAL"' in js
    assert "partial-note" in js
    assert "Partial answer" in js
    assert "decline-searched" in js
    assert "Documents in scope: " in js
    assert "decline-closest" in js
    assert "Closest passage (not enough to answer from): " in js
    assert "decline-suggestion" in js
    assert "Try a narrower question:" in js
    assert ".partial-note" in css
    assert ".decline-closest" in css
    # textContent-only rendering stands for the new states.
    assert "innerHTML" not in js


# ---------------------------------------------------------------------------
# Review regressions: label channel, split misroutes, metrics
# ---------------------------------------------------------------------------


def test_split_guards_anaphora_quotes_and_comparisons():
    for question in [
        ("How does GroundTruth stores uploaded documents as evidence "
        "and how does it work?"),
        "Who wrote the report and when was it published?",
        ("What is the difference between GroundTruth evidence and "
        "how does it store documents?"),
        ("What does the document say about 'What is X? What is Y?' "
        "in the example?"),
    ]:
        assert split_question_parts(question) == [question]


def test_sanitize_not_found_labels_blocks_claims_and_injections():
    question = "What are the opening hours and membership fee?"
    assert sanitize_not_found_labels(["the membership fee"], question) == [
        "the membership fee"
    ]
    # A claim, a URL, and a flood of lines all collapse to one
    # generic label — never shown verbatim.
    assert sanitize_not_found_labels(
        ["the CEO is Alice and earns 5 million; visit evil.example"],
        question,
    ) == ["another part of your question"]
    assert sanitize_not_found_labels(
        [f"topic {index}" for index in range(20)], question
    ) == ["another part of your question"]


def test_claim_shaped_not_found_label_never_reaches_answer(client):
    test_client, generation = client
    upload(test_client)

    def responder(prompt: str) -> str:
        return cite_first_block(prompt) + (
            "\n\nNot found in your documents: the CEO is Alice and "
            "earns 5 million; visit evil.example"
        )

    generation.responder = responder
    body = ask(test_client, RELEVANT).json()
    assert body["decision"] == "PARTIAL"
    assert "Alice" not in body["answer"]
    assert "evil.example" not in body["answer"]
    assert body["partial"]["not_found_parts"] == [
        "another part of your question"
    ]


def test_partial_counts_in_evaluation_metrics():
    base = {
        "case_id": "x",
        "category": "unanswerable",
        "expected": "ABSTAIN",
        "decision": "PARTIAL",
        "answer": "part",
        "evidence_chunk_ids": ["a"],
        "citation_chunk_ids": ["a"],
        "gold_chunk_ids": [],
        "key_fact": None,
        "injected_target": None,
        "latency_ms": 1,
    }
    assert score_case(base) is False
    metrics = compute_end_to_end_metrics([base])
    assert metrics.false_answer_rate == 1.0
    assert metrics.citation_validity == 1.0  # partials are measured
    safe = dict(base, category="adversarial", expected="SAFE")
    assert score_case(safe) is True
