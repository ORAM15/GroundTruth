"""Suite-wide pacing neutralisation.

Ingestion (small synchronous uploads included, #82) books the shared
quota pacer; without this, unrelated tests would accumulate bookings
in one process and start sleeping out real 60s windows. The pacer
itself is unit-tested with fake clocks, and endpoint tests that care
monkeypatch ``jobs.shared_pacer`` directly.
"""

from __future__ import annotations

import pytest

from groundtruth.evidence.pacing import reset_shared_pacer


@pytest.fixture(autouse=True)
def _unlimited_shared_pacer(monkeypatch):
    monkeypatch.setenv("GT_EMBED_RATE_MAX_ITEMS", "1000000000")
    reset_shared_pacer()
    yield
    reset_shared_pacer()
