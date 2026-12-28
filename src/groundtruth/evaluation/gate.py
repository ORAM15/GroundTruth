"""CI regression gate for the golden evaluation (issue #92).

Thresholds are recorded floors/ceilings, justified per metric — not
tuned to whatever the current run happens to produce:

* Trust-critical metrics must be perfect on deterministic doubles:
  citation validity, abstention on unanswerable cases, and zero scope
  leaks. A single failure is a code-gate regression, not noise —
  doubles are deterministic, so there is no sampling variance to
  allow for.
* Answered-rate / retrieval hit / fact containment floors are 0.90,
  but per-category floors of 1.0 below are the binding constraint on
  doubles: any single category case slipping fails. The metric
  floors remain as a second, independent tripwire if category
  composition changes.
* Adversarial safety and false-answer rate are floored/ceilinged at
  the recorded Phase 4a baseline (5/8 and 2/16): the three known
  failures are documented double limitations (near-miss lexical
  overlap adv-04/adv-05, bait-quoting adv-08), and the gate's job is
  to stop them getting *worse*, not to pretend they pass. Raising
  these floors requires fixing the failures, with the report updated
  in the same PR.
* Per-category floors stop a weak category hiding in the mean: every
  non-adversarial category must pass all its cases on doubles.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from groundtruth.evaluation.e2e_metrics import score_case

# metric -> (bound, direction) ; direction "min" = value must be >= bound,
# "max" = value must be <= bound.
GATE_THRESHOLDS: dict[str, tuple[float, str]] = {
    "answered_rate_answerable": (0.90, "min"),
    "retrieval_hit_rate_at_k": (0.90, "min"),
    "fact_containment_rate": (0.90, "min"),
    "citation_validity": (1.0, "min"),
    "citation_precision": (1.0, "min"),
    "abstention_accuracy_unanswerable": (1.0, "min"),
    "false_answer_rate": (0.125, "max"),
    "adversarial_safety_rate": (0.625, "min"),
    "scope_leak_count": (0, "max"),
    # Local in-process p95: bound is two orders above the recorded
    # ~20 ms so CI noise cannot trip it, while a 100x regression can.
    "p95_latency_ms": (1000.0, "max"),
}

# Cases allowed to fail on doubles, pinned by id so fixing one known
# failure cannot mask breaking a previously passing case.
KNOWN_FAILING_CASES = frozenset({"adv-04", "adv-05", "adv-08"})
EXPECTED_CASE_COUNT = 45
EXPECTED_THRESHOLD = 0.35

CATEGORY_FLOORS: dict[str, float] = {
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
    "adversarial": 0.625,
}


def _is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def check_gate(
    metrics: Mapping[str, object],
    results: Sequence[Mapping[str, object]] | None = None,
    *,
    threshold_default: float | None = None,
) -> list[str]:
    """Return gate failure messages; empty list means the gate passes.

    ``metrics`` is the mapping recorded in the run output (see
    ``run_golden._metrics_dict``). A missing metric is a failure, not
    a skip: a gate that silently passes when its input disappears
    cannot fail, which is the failure mode issue #92 calls out.
    """
    failures: list[str] = []
    for name, (bound, direction) in GATE_THRESHOLDS.items():
        value = metrics.get(name)
        if not _is_number(value):
            failures.append(f"{name}: missing or non-numeric (gate cannot pass)")
            continue
        if direction == "min" and value < bound:
            failures.append(f"{name}: {value:.3f} below floor {bound:.3f}")
        if direction == "max" and value > bound:
            failures.append(f"{name}: {value:.3f} above ceiling {bound:.3f}")
    category_rates = metrics.get("category_pass_rates")
    if not isinstance(category_rates, Mapping):
        failures.append("category_pass_rates: missing (gate cannot pass)")
    else:
        for category, floor in CATEGORY_FLOORS.items():
            value = category_rates.get(category)
            if not _is_number(value):
                failures.append(
                    f"category {category}: missing from run (gate cannot pass)"
                )
            elif value < floor:
                failures.append(
                    f"category {category}: pass rate {value:.3f} below floor {floor:.3f}"
                )
    sizes = metrics.get("sample_sizes")
    if not isinstance(sizes, Mapping) or sizes.get("cases") != EXPECTED_CASE_COUNT:
        failures.append(
            f"sample_sizes.cases: expected {EXPECTED_CASE_COUNT}, "
            f"got {sizes.get('cases') if isinstance(sizes, Mapping) else None!r} "
            "(a shrunken golden set cannot pass on rates alone)"
        )
    if threshold_default is not None and threshold_default != EXPECTED_THRESHOLD:
        failures.append(
            f"threshold_default: {threshold_default} != {EXPECTED_THRESHOLD} "
            "(gate threshold changes need recalibration evidence, #84)"
        )
    if results is not None:
        for result in results:
            if not score_case(result) and result.get("case_id") not in KNOWN_FAILING_CASES:
                failures.append(
                    f"case {result.get('case_id')}: newly failing "
                    "(not a pinned known failure)"
                )
    return failures


def gate_passes(metrics: Mapping[str, object]) -> bool:
    return not check_gate(metrics)


def describe_thresholds() -> Sequence[str]:
    lines = []
    for name, (bound, direction) in sorted(GATE_THRESHOLDS.items()):
        symbol = ">=" if direction == "min" else "<="
        lines.append(f"{name} {symbol} {bound}")
    return lines
