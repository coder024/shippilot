"""Token bucket: allows a burst of `capacity`, then a steady `rate` per second. O(1) time and state per key.

State is per process. With N API replicas a caller gets up to N times the limit; the fix at that point is the same
arithmetic in a Redis Lua script.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class TokenBucket:
    def __init__(
        self, capacity: int, rate: float, clock: Callable[[], float] = time.monotonic, max_keys: int = 10_000
    ) -> None:
        if capacity < 1 or rate <= 0:
            raise ValueError("capacity must be >= 1 and rate > 0")
        self.capacity, self.rate, self._clock, self._max_keys = capacity, rate, clock, max_keys
        self._state: dict[str, tuple[float, float]] = {}  # key -> (tokens, last refill)
        self._lock = threading.Lock()

    def take(self, key: str) -> float:
        """0.0 if allowed, otherwise seconds until the next token."""
        with self._lock:
            now = self._clock()
            tokens, last = self._state.get(key, (float(self.capacity), now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)  # lazy refill, no background timer
            allowed = tokens >= 1
            if key not in self._state and len(self._state) >= self._max_keys:
                self._evict_full(now)
            self._state[key] = (tokens - 1 if allowed else tokens, now)
            return 0.0 if allowed else (1 - tokens) / self.rate

    def _evict_full(self, now: float) -> None:
        """A bucket that has refilled is identical to a missing one, so dropping it changes nothing."""
        full = [k for k, (t, last) in self._state.items() if t + (now - last) * self.rate >= self.capacity]
        for k in full:
            del self._state[k]
