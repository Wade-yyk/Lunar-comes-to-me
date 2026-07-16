"""Thread-safe sliding-window limiter shared by message transports."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable


class SlidingWindowRateLimiter:
    def __init__(
        self,
        max_events: int,
        window_seconds: float = 60.0,
        min_interval_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_events < 1:
            raise ValueError("max_events must be positive")
        self.max_events = max_events
        self.window_seconds = max(0.001, float(window_seconds))
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self.clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._last_global = 0.0
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        events = self._events[key]
        cutoff = now - self.window_seconds
        while events and events[0] <= cutoff:
            events.popleft()
        return events

    def available(self, key: str) -> int:
        with self._lock:
            events = self._prune(key, self.clock())
            return max(0, self.max_events - len(events))

    def delay_before_next(self, key: str) -> float:
        with self._lock:
            now = self.clock()
            events = self._prune(key, now)
            if len(events) >= self.max_events:
                return max(0.0, events[0] + self.window_seconds - now)
            return max(0.0, self._last_global + self.min_interval_seconds - now)

    def record(self, key: str) -> None:
        with self._lock:
            now = self.clock()
            self._prune(key, now).append(now)
            self._last_global = now
