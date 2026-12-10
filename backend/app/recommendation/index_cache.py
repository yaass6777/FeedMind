"""The API process's cached TF-IDF index (master spec 11.4).

Article vectors are not rebuilt on every feed request. Each API process keeps
one ``TfidfIndex`` in memory:

- It is built lazily, by the first request that needs it.
- Requests reuse it until ``ttl_seconds`` after it was built. The first request
  at or after that moment rebuilds it.
- If a rebuild fails while a previous index exists, the failure is logged, the
  previous index stays in use, and the next rebuild is attempted one TTL later
  (so a persistent failure costs one attempt per TTL, not one per request).
- If the very first build fails, there is nothing to fall back on: the error
  reaches the caller, nothing is cached, and the next request tries again.

One lock serializes everything: only one build runs at a time, and requests that
arrive during a build wait for it, then use its result.

The cache is process-local and in memory only: each API process (for example
each uvicorn worker) has its own copy, and nothing is stored in the database or
shared between processes. Time is measured with a monotonic clock, so changes to
the system clock do not expire or extend the index.
"""

import logging
import threading
import time
from collections.abc import Callable

from app.recommendation.vectors import TfidfIndex

logger = logging.getLogger(__name__)


class TfidfIndexCache:
    """One lazily built ``TfidfIndex`` with a time-to-live (rules above)."""

    __slots__ = ("_clock", "_expires_at", "_index", "_lock", "_ttl_seconds")

    def __init__(
        self, *, ttl_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """``clock`` returns seconds from an arbitrary fixed point (monotonic)."""
        if not ttl_seconds > 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._index: TfidfIndex | None = None
        self._expires_at = 0.0

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def get(self, build: Callable[[], TfidfIndex]) -> TfidfIndex:
        """The cached index, first calling ``build`` if there is none or it expired.

        ``build`` is only called while the lock is held. An exception from it
        propagates only when there is no previous index to keep.
        """
        with self._lock:
            previous = self._index
            if previous is not None and self._clock() < self._expires_at:
                return previous
            try:
                index = build()
            except Exception:
                if previous is None:
                    raise
                logger.exception(
                    "Rebuilding the TF-IDF index failed; keeping the previous index"
                    " and retrying in %s seconds",
                    self._ttl_seconds,
                )
                index = previous
            # Measured once the build has finished (or failed).
            self._index = index
            self._expires_at = self._clock() + self._ttl_seconds
            return index
