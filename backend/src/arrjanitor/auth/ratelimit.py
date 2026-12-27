"""In-memory failed-login limiter (10 failures per client IP per 5 minutes -> 429) and failed-key logging."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque


class LoginLimiter:
    def __init__(self, max_failures: int = 10, window_s: float = 300.0) -> None:
        self.max_failures, self.window_s = max_failures, window_s
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._fails[key]
        while q and now - q[0] > self.window_s:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.max_failures

    def failure(self, key: str) -> None:
        with self._lock:
            self._prune(key, time.monotonic()).append(time.monotonic())

    def success(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


class FailureLog:
    """Rate-limited warning for rejected credentials that are not rate limited themselves (security F6).

    The first rejection is logged at once; later ones within ``interval_s`` are counted and reported in the next
    line, so a flood produces one line per interval. Only the client IP is logged, never key material.
    """

    def __init__(self, what: str, interval_s: float = 60.0) -> None:
        self.what, self.interval_s = what, interval_s
        self._last = float("-inf")
        self._suppressed = 0
        self._lock = threading.Lock()
        self._log = logging.getLogger("arrjanitor.auth")

    def failure(self, ip: str) -> None:
        with self._lock:
            now = time.monotonic()
            if now - self._last < self.interval_s:
                self._suppressed += 1
                return
            extra, self._suppressed, self._last = self._suppressed, 0, now
        more = f" ({extra} more rejected since the last message)" if extra else ""
        self._log.warning("rejected invalid %s from %s%s", self.what, ip, more)
