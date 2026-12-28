"""Structured per-query observability log (issue #92).

One JSON log line per query request that reaches the endpoint
(validation failures rejected by the framework before the handler
are not logged here), emitted on the
``groundtruth.api.app`` logger at INFO with the fixed prefix
``query_observability``. The field set is an allowlist — exactly the
keys built in :meth:`QueryObservation.emit` and nothing else:

``event``, ``request_id`` (random uuid4 hex, not derived from user
data), ``decision``, ``status_code``, ``scope_size`` (number of
selected documents, or ``null`` for library-wide), ``evidence_count`` (returned evidence, not
internal candidates),
``citation_count``, ``embedding_calls``, ``embedding_texts``,
``generation_calls``,
``retrieval_ms``, ``generation_ms``, ``total_ms``.

Deliberately absent: question text, document text/titles/filenames,
document/chunk ids, scores, provider payloads, secrets, and any
personal data. Counts and timings are enough to diagnose gate,
scope, quota and latency behaviour after the fact without turning
logs into a copy of the corpus. Redaction is tested in
``tests/test_gt92_evaluation_observability.py``.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

logger = logging.getLogger("groundtruth.api.app")


@dataclass
class QueryObservation:
    """Mutable counters/timers for one query request."""

    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    scope_size: int | None = None
    evidence_count: int = 0
    citation_count: int = 0
    embedding_calls: int = 0
    embedding_texts: int = 0
    generation_calls: int = 0
    retrieval_ms: float = 0.0
    generation_ms: float = 0.0
    _started: float = field(default_factory=time.perf_counter)

    def record_search(self, elapsed_ms: float) -> None:
        self.retrieval_ms += elapsed_ms

    def record_generation(self, elapsed_ms: float) -> None:
        self.generation_ms += elapsed_ms

    def emit(self, *, decision: str, status_code: int) -> None:
        payload = {
            "event": "query_observability",
            "request_id": self.request_id,
            "decision": decision,
            "status_code": status_code,
            "scope_size": self.scope_size,
            "evidence_count": self.evidence_count,
            "citation_count": self.citation_count,
            "embedding_calls": self.embedding_calls,
            "embedding_texts": self.embedding_texts,
            "generation_calls": self.generation_calls,
            "retrieval_ms": round(self.retrieval_ms, 3),
            "generation_ms": round(self.generation_ms, 3),
            "total_ms": round((time.perf_counter() - self._started) * 1000.0, 3),
        }
        logger.info("query_observability %s", json.dumps(payload, sort_keys=True))


class CountingEmbeddingProvider:
    """Wrap an embedding provider, counting calls for observability.

    Attribute access delegates to the wrapped provider so provider
    name/model checks elsewhere keep working unchanged.
    """

    def __init__(self, inner, observation: QueryObservation) -> None:
        self._inner = inner
        self._observation = observation

    def __getattr__(self, name):
        if name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)

    def embed(self, texts: Sequence[str]):
        self._observation.embedding_calls += 1
        self._observation.embedding_texts += len(texts)
        return self._inner.embed(texts)


class CountingGenerationProvider:
    """Wrap a generation provider, counting calls and timing them."""

    def __init__(self, inner, observation: QueryObservation) -> None:
        self._inner = inner
        self._observation = observation

    def __getattr__(self, name):
        if name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)

    def generate(self, prompt: str) -> str:
        self._observation.generation_calls += 1
        started = time.perf_counter()
        try:
            return self._inner.generate(prompt)
        finally:
            self._observation.record_generation(
                (time.perf_counter() - started) * 1000.0
            )
