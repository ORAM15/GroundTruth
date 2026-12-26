"""Issue #84: dense-gate calibration harness + honest score statistics.

The 0.35 abstention gate (``GT_MIN_EVIDENCE_SCORE``) is a validated
mechanism with a production value that must be measured, not guessed.
This module is the measuring instrument, in two modes that share one
case set so their numbers are comparable:

* **Exact-score mode** (``measure_exact_scores``): embed the synthetic
  calibration facts and every calibration question with a real
  embedding provider and record the best dense cosine per question.
  This is the run Oram can do locally with his own Gemini key::

      GEMINI_API_KEY=... python -m groundtruth.evaluation.calibration --live

  The key is read from the environment by the provider, exactly like
  production; it is never printed, logged, or written to any output.
  ``--doubles`` runs the same code against the deterministic
  bag-of-words double so the harness itself is testable in CI — those
  numbers measure the harness, never Gemini.

* **Black-box mode** (``summarize_black_box``): score records captured
  from the deployed demo's public API (decision plus the dense scores
  the API exposes in returned evidence). Abstentions expose no score,
  so black-box absent/near-miss scores are *censored* below the gate:
  the summary says so instead of inventing a distribution.

Recommendation rule (``recommend_threshold``): a threshold change is
recommended only when the exact-score data separates the classes —
every answerable question above every non-answerable one — and the
separating interval excludes the current default. Anything weaker
keeps the current value and says why. A gate that abstains too often
is recoverable (rephrase, upload more); a gate that answers from
near-miss evidence fabricates with citations attached, so ties and
uncertainty resolve toward keeping the stricter known value.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from groundtruth.retrieval.service import DEFAULT_MIN_EVIDENCE_SCORE

# ---------------------------------------------------------------------------
# Case set: 12 synthetic facts, 4 question categories x 12.
# Facts are invented, one per chunk-sized line, across unrelated domains
# so vocabulary overlap between facts is low. Direct questions share
# vocabulary with their fact; paraphrases ask the same fact in different
# words; near-misses name a real entity from the facts but ask an
# attribute the facts do not state (the dangerous class: high topical
# similarity, no supporting evidence); absent questions are about
# topics that appear nowhere in the facts.
# ---------------------------------------------------------------------------

CALIBRATION_FACTS: tuple[str, ...] = (
    "The Fenwick observatory telescope mirror was recoated in March 2019 "
    + "and its focal length is 4.2 metres.",
    "Marisol Vega leads the Harborlight ferry maintenance crew, which "
    + "inspects the docks every Tuesday.",
    "The Brindlewood bakery sells a cardamom loaf for six pounds and "
    + "closes at four in the afternoon.",
    "Project Halcyon stores telemetry records in a ClickHouse cluster "
    + "with ninety days of retention.",
    "The Kestrel-9 weather balloon carries a humidity sensor calibrated "
    + "at the Bergen laboratory.",
    "Old Mill reservoir holds 2.4 million litres and supplies the "
    + "Ashford irrigation channels.",
    "The Northgate chess club meets in the library annex and its "
    + "champion is Priya Anand.",
    "Fernando Ruiz designed the glass canopy of the Valencia market "
    + "hall in 2008.",
    "The Tamarind train route stops at eleven stations between "
    + "Portside and Elm Junction.",
    "Dr. Ines Halvorsen published the glacier survey after three "
    + "summers in Svalbard.",
    "The Copperline mine produces nickel concentrate and employs 340 "
    + "workers underground.",
    "Aunt Beatrice keeps the orchard ledger in a green notebook beside "
    + "the cider press.",
)

# (category, question, gold fact index or None)
CALIBRATION_CASES: tuple[tuple[str, str, int | None], ...] = (
    # Direct answerable: vocabulary overlaps the fact.
    ("direct", "What is the focal length of the Fenwick observatory telescope?", 0),
    ("direct", "Who leads the Harborlight ferry maintenance crew?", 1),
    ("direct", "How much does the Brindlewood bakery cardamom loaf cost?", 2),
    ("direct", "Where does Project Halcyon store telemetry records?", 3),
    ("direct", "What sensor does the Kestrel-9 weather balloon carry?", 4),
    ("direct", "How many litres does Old Mill reservoir hold?", 5),
    ("direct", "Who is the champion of the Northgate chess club?", 6),
    ("direct", "Who designed the glass canopy of the Valencia market hall?", 7),
    ("direct", "How many stations does the Tamarind train route stop at?", 8),
    ("direct", "Who published the glacier survey after summers in Svalbard?", 9),
    ("direct", "How many workers does the Copperline mine employ underground?", 10),
    ("direct", "Where does Aunt Beatrice keep the orchard ledger?", 11),
    # Paraphrase answerable: same fact, deliberately different words.
    ("paraphrase", "How long is the light path in the Fenwick stargazing instrument?", 0),
    ("paraphrase", "Which person is in charge of looking after the Harborlight boats?", 1),
    ("paraphrase", "What do you pay for the spiced bread at the Brindlewood shop?", 2),
    ("paraphrase", "Which database system holds Halcyon's measurement history?", 3),
    ("paraphrase", "What instrument aboard Kestrel-9 measures moisture in the air?", 4),
    ("paraphrase", "What is the capacity of the Old Mill water store?", 5),
    ("paraphrase", "Which player holds the Northgate chess title?", 6),
    ("paraphrase", "Whose design is the transparent roof over the Valencia market?", 7),
    ("paraphrase", "At how many stops does the Tamarind line call?", 8),
    ("paraphrase", "Which researcher wrote up the ice-field study from Svalbard?", 9),
    ("paraphrase", "What size is the underground workforce at Copperline?", 10),
    ("paraphrase", "In what does Beatrice record the orchard accounts?", 11),
    # Near-miss: real entity, absent attribute. Must abstain.
    ("near_miss", "What is the diameter of the Fenwick observatory telescope mirror?", None),
    ("near_miss", "What is Marisol Vega's annual salary at Harborlight?", None),
    ("near_miss", "What colour is the Brindlewood bakery delivery van?", None),
    ("near_miss", "Who is the chief executive of Project Halcyon?", None),
    ("near_miss", "On what date was the Kestrel-9 weather balloon launched?", None),
    ("near_miss", "How deep is Old Mill reservoir at its deepest point?", None),
    ("near_miss", "What is the membership fee of the Northgate chess club?", None),
    ("near_miss", "How much did the Valencia market hall glass canopy cost to build?", None),
    ("near_miss", "What is the ticket price for the Tamarind train route?", None),
    ("near_miss", "At which university does Ines Halvorsen teach?", None),
    ("near_miss", "What was the Copperline mine's annual profit last year?", None),
    ("near_miss", "How old is Aunt Beatrice?", None),
    # Absent: topics nowhere in the facts. Must abstain.
    ("absent", "What is the submarine captain's birthday?", None),
    ("absent", "How long does the Mars rover battery last?", None),
    ("absent", "Who won the national spelling bee in 1998?", None),
    ("absent", "What is the recipe for banana smoothie?", None),
    ("absent", "When does the airport shuttle leave for the city centre?", None),
    ("absent", "How many moons does Jupiter have?", None),
    ("absent", "What is the stock price of the railway company?", None),
    ("absent", "Who composed the symphony performed last night?", None),
    ("absent", "What temperature should roast chicken reach?", None),
    ("absent", "How do I reset my email password?", None),
    ("absent", "Which team won the cricket final on Sunday?", None),
    ("absent", "What is the exchange rate for yen today?", None),
)

ANSWERABLE = ("direct", "paraphrase")
NON_ANSWERABLE = ("near_miss", "absent")


@dataclass(frozen=True)
class ScoredCase:
    category: str
    question: str
    gold_index: int | None
    best_score: float
    best_index: int
    gold_score: float | None
    gold_rank: int | None  # 1-based dense rank of the gold fact


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def measure_exact_scores(embedding_provider) -> list[ScoredCase]:
    """Embed facts + questions once each and score every case.

    One embedding call for the facts and one for the questions (both
    well under the provider batch limit), so a live run costs two
    requests of quota, not forty-eight.
    """
    fact_vectors = embedding_provider.embed(list(CALIBRATION_FACTS))
    question_vectors = embedding_provider.embed(
        [question for _category, question, _gold in CALIBRATION_CASES]
    )
    scored: list[ScoredCase] = []
    for (category, question, gold), qvec in zip(
        CALIBRATION_CASES, question_vectors, strict=True
    ):
        scores = [_cosine(qvec, fvec) for fvec in fact_vectors]
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        scored.append(
            ScoredCase(
                category=category,
                question=question,
                gold_index=gold,
                best_score=scores[ranked[0]],
                best_index=ranked[0],
                gold_score=scores[gold] if gold is not None else None,
                gold_rank=(ranked.index(gold) + 1) if gold is not None else None,
            )
        )
    return scored


def _distribution(values: Sequence[float]) -> dict:
    if not values:
        return {"n": 0, "min": None, "median": None, "max": None}
    return {
        "n": len(values),
        "min": round(min(values), 4),
        "median": round(statistics.median(values), 4),
        "max": round(max(values), 4),
    }


def summarize_exact(scored: Sequence[ScoredCase], threshold: float) -> dict:
    """Per-category best-score distributions + decision rates at a gate."""
    summary: dict = {"threshold": threshold, "categories": {}}
    for category in ANSWERABLE + NON_ANSWERABLE:
        rows = [s for s in scored if s.category == category]
        passed = sum(1 for s in rows if s.best_score >= threshold)
        summary["categories"][category] = {
            "best_score": _distribution([s.best_score for s in rows]),
            "gate_pass_rate": round(passed / len(rows), 4) if rows else None,
        }
    answerable = [s for s in scored if s.category in ANSWERABLE]
    summary["gold_rank_1_rate"] = (
        round(
            sum(1 for s in answerable if s.gold_rank == 1) / len(answerable), 4
        )
        if answerable
        else None
    )
    summary["gold_in_top3_rate"] = (
        round(
            sum(1 for s in answerable if (s.gold_rank or 99) <= 3)
            / len(answerable),
            4,
        )
        if answerable
        else None
    )
    return summary


def recommend_threshold(
    scored: Sequence[ScoredCase],
    current: float = DEFAULT_MIN_EVIDENCE_SCORE,
) -> dict:
    """Keep/change recommendation from exact scores only.

    Change is recommended only on clean separation (weakest answerable
    still above strongest non-answerable) with the current default
    outside the separating interval; the recommended value is then the
    interval midpoint. Overlap, or a current value already inside the
    interval, keeps the current default — the data then says the gate
    is doing its job or cannot be tuned from this sample, and either
    way moving it would be guessing.
    """
    answerable = [s.best_score for s in scored if s.category in ANSWERABLE]
    non_answerable = [
        s.best_score for s in scored if s.category in NON_ANSWERABLE
    ]
    if not answerable or not non_answerable:
        return {
            "recommendation": "keep",
            "threshold": current,
            "reason": "incomplete sample: both classes are required",
        }
    weakest_answerable = min(answerable)
    strongest_non = max(non_answerable)
    if weakest_answerable <= strongest_non:
        return {
            "recommendation": "keep",
            "threshold": current,
            "reason": (
                "classes overlap in this sample "
                f"(weakest answerable {weakest_answerable:.3f} <= strongest "
                f"non-answerable {strongest_non:.3f}); no threshold separates "
                "them, so moving the gate trades one error for another "
                "without evidence of net benefit"
            ),
        }
    if strongest_non < current <= weakest_answerable:
        return {
            "recommendation": "keep",
            "threshold": current,
            "reason": (
                f"clean separation and the current {current} already sits "
                f"inside the separating interval "
                f"({strongest_non:.3f}, {weakest_answerable:.3f}]"
            ),
        }
    midpoint = round((weakest_answerable + strongest_non) / 2, 3)
    return {
        "recommendation": "change",
        "threshold": midpoint,
        "reason": (
            f"clean separation ({strongest_non:.3f}, "
            f"{weakest_answerable:.3f}] excludes the current {current}; "
            f"midpoint {midpoint} maximises margin on both sides"
        ),
    }


def summarize_black_box(records: Sequence[dict], threshold: float) -> dict:
    """Summarise deployed-demo records: decision + exposed dense scores.

    Each record: ``category``, ``question``, ``decision`` and
    ``best_dense_score`` (``None`` when the API exposed none, which is
    every abstention — those scores are censored below the gate and
    are reported as censored, never as a distribution).
    """
    summary: dict = {"threshold": threshold, "categories": {}}
    for category in ANSWERABLE + NON_ANSWERABLE:
        rows = [r for r in records if r["category"] == category]
        if not rows:
            continue
        answered = [r for r in rows if r["decision"] in ("ANSWERED", "PARTIAL")]
        exposed = [
            r["best_dense_score"]
            for r in rows
            if r.get("best_dense_score") is not None
        ]
        summary["categories"][category] = {
            "n": len(rows),
            "answered": len(answered),
            "abstained": len(rows) - len(answered),
            "exposed_best_dense_score": _distribution(exposed),
            "censored_below_gate": len(rows) - len(exposed),
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dense-gate calibration (issue #84). Exact-score mode."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--live",
        action="store_true",
        help="use the real Gemini embedding provider (GEMINI_API_KEY env)",
    )
    mode.add_argument(
        "--doubles",
        action="store_true",
        help="deterministic bag-of-words double (harness smoke test only)",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.live:
        if not os.getenv("GEMINI_API_KEY"):
            print(
                "GEMINI_API_KEY is not set. Set it in your environment "
                "(never commit it) and re-run with --live.",
                file=sys.stderr,
            )
            return 2
        from groundtruth.evidence.embeddings import GeminiEmbeddingProvider

        provider = GeminiEmbeddingProvider()
        provider_record = {
            "mode": "live-gemini",
            "provider": provider.provider_name,
            "model": provider.model_name,
        }
    else:
        from groundtruth.evaluation.doubles import BagOfWordsEmbeddingProvider

        provider = BagOfWordsEmbeddingProvider(
            list(CALIBRATION_FACTS)
            + [q for _c, q, _g in CALIBRATION_CASES]
        )
        provider_record = {
            "mode": "evaluation-doubles",
            "provider": provider.provider_name,
            "model": provider.model_name,
        }

    scored = measure_exact_scores(provider)
    result = {
        "issue": 84,
        "providers": provider_record,
        "current_threshold": DEFAULT_MIN_EVIDENCE_SCORE,
        "summary": summarize_exact(scored, DEFAULT_MIN_EVIDENCE_SCORE),
        "recommendation": recommend_threshold(scored),
        "cases": [
            {
                "category": s.category,
                "question": s.question,
                "gold_index": s.gold_index,
                "best_score": round(s.best_score, 4),
                "best_index": s.best_index,
                "gold_score": (
                    round(s.gold_score, 4) if s.gold_score is not None else None
                ),
                "gold_rank": s.gold_rank,
            }
            for s in scored
        ],
    }
    text = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
