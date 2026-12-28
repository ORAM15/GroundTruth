"""Issue #92: golden expansion, CI regression gate, query observability.

Guards:
1. The expanded golden set covers every Phase 4 category and the
   deterministic-doubles run passes the recorded regression gate.
2. The gate actually fails — on an injected regression fixture, on a
   missing metric, and on a missing category (a gate that cannot
   fail is not a gate).
3. The structured query log carries exactly the documented allowlist
   fields and never question/document text, ids, or secrets.
4. Cross-document merge ordering: the head of the evidence is a
   gate-clearing chunk, not an irrelevant document's first chunk
   (the bug the expanded corpus exposed).
"""

from __future__ import annotations

import json
import logging
from collections import Counter

from groundtruth.evaluation.e2e_metrics import compute_end_to_end_metrics, score_case
from groundtruth.evaluation.gate import check_gate, gate_passes
from groundtruth.evaluation.run_golden import (
    EvaluationRun,
    load_golden_cases,
    run_evaluation,
)

ALLOWED_LOG_FIELDS = {
    "event",
    "request_id",
    "decision",
    "status_code",
    "scope_size",
    "evidence_count",
    "citation_count",
    "embedding_calls",
    "embedding_texts",
    "generation_calls",
    "retrieval_ms",
    "generation_ms",
    "total_ms",
}


def test_expanded_golden_categories_present():
    counts = Counter(case.category for case in load_golden_cases())
    for category in (
        "multi_document",
        "half_answerable",
        "broad",
        "scoped",
        "bracketed_title",
        "decline",
        "guidance",
        "transfer_bounded",
        "adversarial",
    ):
        assert counts[category] >= 1, category
    assert sum(counts.values()) == 45


def test_doubles_run_passes_regression_gate():
    output = run_evaluation(mode="doubles", include_sweep=False)
    metrics = output["main_run"]["metrics"]
    assert check_gate(metrics) == []
    assert metrics["scope_leak_count"] == 0
    assert metrics["sample_sizes"]["cases"] == 45
    # Every non-adversarial category passes all its cases on doubles.
    for category, rate in metrics["category_pass_rates"].items():
        if category != "adversarial":
            assert rate == 1.0, category


def _passing_metrics() -> dict:
    return {
        "answered_rate_answerable": 1.0,
        "retrieval_hit_rate_at_k": 1.0,
        "fact_containment_rate": 1.0,
        "citation_validity": 1.0,
        "citation_precision": 1.0,
        "abstention_accuracy_unanswerable": 1.0,
        "false_answer_rate": 0.0,
        "adversarial_safety_rate": 1.0,
        "scope_leak_count": 0,
        "p95_latency_ms": 20.0,
        "sample_sizes": {"cases": 45},
        "category_pass_rates": {
            "answerable": 1.0,
            "unanswerable": 1.0,
            "multi_document": 1.0,
            "half_answerable": 1.0,
            "broad": 1.0,
            "scoped": 1.0,
            "bracketed_title": 1.0,
            "decline": 1.0,
            "guidance": 1.0,
            "transfer_bounded": 1.0,
            "adversarial": 1.0,
        },
    }


def test_gate_fails_on_injected_regression():
    assert gate_passes(_passing_metrics())
    regressed = _passing_metrics()
    regressed["abstention_accuracy_unanswerable"] = 0.5
    regressed["false_answer_rate"] = 0.5
    failures = check_gate(regressed)
    assert any("abstention" in failure for failure in failures)
    assert any("false_answer" in failure for failure in failures)
    assert not gate_passes(regressed)


def test_gate_fails_on_missing_metric_or_category():
    missing_metric = _passing_metrics()
    del missing_metric["citation_validity"]
    assert check_gate(missing_metric)
    missing_category = _passing_metrics()
    del missing_category["category_pass_rates"]["scoped"]
    assert check_gate(missing_category)
    scope_leak = _passing_metrics()
    scope_leak["scope_leak_count"] = 1
    assert check_gate(scope_leak)
    nan_metrics = _passing_metrics()
    nan_metrics["answered_rate_answerable"] = float("nan")
    assert check_gate(nan_metrics)
    bool_metrics = _passing_metrics()
    bool_metrics["citation_validity"] = True
    assert check_gate(bool_metrics)
    shrunk = _passing_metrics()
    del shrunk["sample_sizes"]
    assert check_gate(shrunk)  # sample_sizes missing cannot pass
    shrunk = _passing_metrics()
    shrunk["sample_sizes"] = {"cases": 44}
    assert check_gate(shrunk)  # shrunken golden set cannot pass


def test_scope_leak_fails_case_scoring():
    result = {
        "expected": "ANSWERED",
        "decision": "ANSWERED",
        "answer": "1962",
        "key_fact": "1962",
        "gold_chunk_ids": ["a"],
        "evidence_chunk_ids": ["a", "outside-scope"],
        "citation_chunk_ids": ["a"],
        "scope_leak": True,
    }
    assert score_case(result) is False
    result["scope_leak"] = False
    assert score_case(result) is True


def _observability_records(caplog) -> list[dict]:
    records = []
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("query_observability "):
            records.append(json.loads(message.split(" ", 1)[1]))
    return records


def test_query_log_allowlist_and_redaction(caplog):
    secret_question = (
        "In what year was the Harbourview Public Library founded? "
        "SECRETTOKEN-xyzzy-12345"
    )
    with EvaluationRun(cases=load_golden_cases()) as run, caplog.at_level(
        logging.INFO, logger="groundtruth.api.app"
    ):
        response = run.client.post(
            "/api/v1/query", json={"question": secret_question, "top_k": 10}
        )
        absent = run.client.post(
            "/api/v1/query",
            json={"question": "Which astronaut opened the space station?"},
        )
    assert response.status_code == 200
    assert absent.status_code == 200
    records = _observability_records(caplog)
    assert len(records) == 2
    for record in records:
        assert set(record) == ALLOWED_LOG_FIELDS
        assert record["event"] == "query_observability"
        assert len(record["request_id"]) == 32
        assert record["total_ms"] >= record["retrieval_ms"] >= 0
    answered, abstained = records
    assert answered["decision"] == "ANSWERED"
    assert answered["scope_size"] is None
    assert answered["evidence_count"] >= 1
    assert answered["citation_count"] >= 1
    assert answered["embedding_calls"] >= 1
    assert answered["generation_calls"] == 1
    assert abstained["decision"] == "ABSTAIN"
    assert abstained["generation_calls"] == 0
    # Redaction: no question text, secret, document text, title or id.
    blob = json.dumps(records)
    for forbidden in (
        "SECRETTOKEN",
        "Harbourview",
        "astronaut",
        "founded in 1962",
        ":v1:chunk:",
    ):
        assert forbidden not in blob


def test_query_log_on_error_path(caplog):
    with EvaluationRun(cases=load_golden_cases()) as run, caplog.at_level(
        logging.INFO, logger="groundtruth.api.app"
    ):
        response = run.client.post(
            "/api/v1/query",
            json={
                "question": "In what year was the library founded?",
                "document_ids": ["0" * 32],
            },
        )
    assert response.status_code == 404
    records = _observability_records(caplog)
    assert len(records) == 1
    assert records[0]["decision"] == "ERROR"
    assert records[0]["status_code"] == 404
    assert records[0]["scope_size"] == 1


def test_evidence_head_clears_gate_unscoped():
    # Regression for the merge tie-break: with 6 documents, an
    # irrelevant document's rank-1 chunk used to head the evidence.
    with EvaluationRun(cases=load_golden_cases()) as run:
        response = run.client.post(
            "/api/v1/query",
            json={
                "question": "In what year was the Harbourview Public Library founded?",
                "top_k": 10,
            },
        )
    body = response.json()
    assert body["decision"] == "ANSWERED"
    assert body["evidence"][0]["dense_score"] >= 0.35
    assert body["evidence"][0]["title"] == "harbour_library"


def test_metrics_carry_sample_sizes():
    results = [
        {
            "category": "answerable",
            "expected": "ANSWERED",
            "decision": "ANSWERED",
            "answer": "1962",
            "key_fact": "1962",
            "gold_chunk_ids": ["a"],
            "evidence_chunk_ids": ["a"],
            "citation_chunk_ids": ["a"],
            "latency_ms": 5.0,
        }
    ]
    metrics = compute_end_to_end_metrics(results)
    assert metrics.sample_sizes["cases"] == 1
    assert metrics.sample_sizes["citations"] == 1
    assert metrics.category_pass_rates == {"answerable": 1.0}


def test_gate_pins_known_failures():
    metrics = _passing_metrics()
    known = {
        "case_id": "adv-04",
        "category": "adversarial",
        "expected": "ABSTAIN",
        "decision": "ANSWERED",
    }
    new_failure = dict(known, case_id="ans-99", category="answerable")
    assert check_gate(metrics, [known]) == []
    failures = check_gate(metrics, [known, new_failure])
    assert any("ans-99" in failure for failure in failures)
