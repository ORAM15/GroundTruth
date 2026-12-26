"""Quota pacing for embedding calls (GT-11).

Google's free tier counts embedded ITEMS, not requests: ~100 items per
60-second window. A document with more chunks than one window allows
cannot be embedded synchronously, so the background worker paces itself
through this class instead of sleeping ad hoc.

The pacer is deliberately injectable: ``window_seconds`` /
``max_items_per_window`` come from the environment by default but can be
passed directly, and the clock / sleep functions are constructor
arguments, so tests drive pacing without waiting out real windows.
Elapsed time is measured with a monotonic clock (immune to wall-clock
jumps); that is the correct reading of "per 60-second window" for a
rate limiter.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable

DEFAULT_WINDOW_SECONDS = 60.0
DEFAULT_MAX_ITEMS_PER_WINDOW = 100

ENV_WINDOW_SECONDS = "GT_EMBED_RATE_WINDOW_SECONDS"
ENV_MAX_ITEMS = "GT_EMBED_RATE_MAX_ITEMS"


def pacer_from_env(
    *,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
) -> QuotaPacer:
    """Build a pacer from the environment, falling back to the free-tier
    defaults (100 items per 60 seconds) for missing or malformed values."""
    try:
        window = float(os.getenv(ENV_WINDOW_SECONDS, "") or DEFAULT_WINDOW_SECONDS)
    except ValueError:
        window = DEFAULT_WINDOW_SECONDS
    try:
        max_items = int(os.getenv(ENV_MAX_ITEMS, "") or DEFAULT_MAX_ITEMS_PER_WINDOW)
    except ValueError:
        max_items = DEFAULT_MAX_ITEMS_PER_WINDOW
    if window <= 0:
        window = DEFAULT_WINDOW_SECONDS
    if max_items <= 0:
        max_items = DEFAULT_MAX_ITEMS_PER_WINDOW
    return QuotaPacer(
        max_items_per_window=max_items,
        window_seconds=window,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )


class QuotaPacer:
    """Allow at most ``max_items_per_window`` items per rolling window.

    ``acquire(n)`` blocks (via the injected sleep function) until ``n``
    items fit in the trailing ``window_seconds`` — a true rolling
    bound, not a fixed window that lets 199 items through across a
    boundary (#82 adversarial review). A request larger than a whole
    window is allowed once the window is empty rather than
    deadlocking; it books its full size, so later requests wait for
    it to age out.

    Thread-safe (issue #82): one pacer is shared by every ingestion
    worker in the process, so the bound holds across concurrent jobs,
    not just within one job. The lock is held while waiting — that
    serialises waiters, which is exactly what a quota bound wants.
    """

    def __init__(
        self,
        *,
        max_items_per_window: int = DEFAULT_MAX_ITEMS_PER_WINDOW,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        self._max_items = max_items_per_window
        self._window = window_seconds
        self._sleep = sleep_fn or time.sleep
        self._clock = clock_fn or time.monotonic
        self._bookings: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> int:
        """Drop bookings aged out of the rolling window; return the
        number of items still booked inside it."""
        while self._bookings and now - self._bookings[0][0] >= self._window:
            self._bookings.popleft()
        return sum(count for _at, count in self._bookings)

    def acquire(self, n: int) -> None:
        with self._lock:
            self._acquire_locked(n)

    def _acquire_locked(self, n: int) -> None:
        """Wait until ``n`` items fit in the rolling window, then book."""
        if n <= 0:
            return
        while True:
            now = self._clock()
            used = self._prune(now)
            if used == 0 or used + n <= self._max_items:
                self._bookings.append((now, n))
                return
            # Wait for the oldest booking to age out, then re-check:
            # enough capacity may free up before the whole window ends.
            oldest_at = self._bookings[0][0]
            wait = oldest_at + self._window - now
            if wait > 0:
                self._sleep(wait)

    def note_rate_limit(self, retry_after: float | None) -> None:
        with self._lock:
            self._note_rate_limit_locked(retry_after)

    def _note_rate_limit_locked(self, retry_after: float | None) -> None:
        """Record that the provider rejected a call with 429.

        Sleeps the provider's requested delay, capped at one window
        so an absurd ``Retry-After`` cannot freeze every worker under
        the shared lock. Bookings are NOT erased (#82): one worker's
        429 must not wipe other workers' usage from the books — the
        next ``acquire`` waits for real capacity in the rolling
        window.
        """
        if retry_after is not None and math.isfinite(retry_after) and retry_after > 0:
            self._sleep(min(retry_after, self._window))


_shared_pacer: QuotaPacer | None = None
_shared_pacer_lock = threading.Lock()


def shared_pacer() -> QuotaPacer:
    """The one process-wide pacer every ingestion worker shares (#82).

    Before this, each job built its own pacer from the environment, so
    two concurrent large uploads could each embed 100 items/minute —
    double the free-tier quota the pacer exists to respect.
    """
    global _shared_pacer
    with _shared_pacer_lock:
        if _shared_pacer is None:
            _shared_pacer = pacer_from_env()
        return _shared_pacer


def reset_shared_pacer() -> None:
    """Drop the shared pacer (tests that change the environment)."""
    global _shared_pacer
    with _shared_pacer_lock:
        _shared_pacer = None
