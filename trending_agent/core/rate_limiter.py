"""
trending_agent/core/rate_limiter.py

Token bucket per source. A source can have several windows at once
(e.g. 30/minute AND 1000/day); a request waits until every window allows it.

    from trending_agent.core.rate_limiter import limiter_for
    lim = limiter_for(cfg.id, cfg.rate_limit)     # shared per source id
    lim.acquire()                                 # blocks until allowed
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

WINDOWS = {"per_second": 1.0, "per_minute": 60.0, "per_hour": 3600.0, "per_day": 86400.0}


class TokenBucket:
    """Refills `rate` tokens/second up to `capacity`. Thread-safe."""

    def __init__(self, rate: float, capacity: float, clock: Callable[[], float] = time.monotonic) -> None:
        if rate <= 0 or capacity <= 0:
            raise ValueError("rate and capacity must be > 0")
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self._clock = clock
        self._last = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        self.tokens = min(self.capacity, self.tokens + (now - self._last) * self.rate)
        self._last = now

    def wait_time(self, tokens: float = 1.0) -> float:
        """Seconds until `tokens` are available (0 if now)."""
        with self._lock:
            self._refill()
            short = tokens - self.tokens
            return 0.0 if short <= 0 else short / self.rate

    def try_acquire(self, tokens: float = 1.0) -> bool:
        with self._lock:
            self._refill()
            if self.tokens >= tokens:
                self.tokens -= tokens
                return True
            return False


class RateLimiter:
    """All windows for one source. Empty = unlimited."""

    def __init__(self, name: str, buckets: list[TokenBucket] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.name = name
        self.buckets = buckets or []
        self._sleep = sleep
        self._lock = threading.Lock()
        self.total_wait = 0.0

    @classmethod
    def from_limits(cls, name: str, limits: Any = None, **kw) -> RateLimiter:
        """Build from a dict / RateLimit model: {per_minute: 30, per_day: 1000}."""
        if limits is None:
            data = {}
        elif hasattr(limits, "model_dump"):
            data = limits.model_dump()
        else:
            data = dict(limits)
        burst = data.get("burst")
        buckets = []
        for key, seconds in WINDOWS.items():
            n = data.get(key)
            if n:
                # burst capacity: full window for small limits, capped for big ones;
                # `burst: 1` spaces requests evenly (hosts like GDELT reject back-to-back calls)
                cap = max(1.0, min(n, 10.0)) if not burst else max(1.0, min(float(burst), n))
                buckets.append(TokenBucket(rate=n / seconds, capacity=cap))
        return cls(name, buckets, **kw)

    @property
    def unlimited(self) -> bool:
        return not self.buckets

    def acquire(self, tokens: float = 1.0, timeout: float | None = None) -> bool:
        """Block until every bucket allows the request. False if timeout hit."""
        if self.unlimited:
            return True
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._lock:  # one waiter at a time keeps order fair
            while True:
                wait = max(b.wait_time(tokens) for b in self.buckets)
                if wait <= 0 and all(b.wait_time(tokens) <= 0 for b in self.buckets):
                    for b in self.buckets:
                        b.try_acquire(tokens)
                    return True
                if deadline is not None and time.monotonic() + wait > deadline:
                    return False
                self.total_wait += wait
                self._sleep(wait)


_registry: dict[str, RateLimiter] = {}
_registry_lock = threading.Lock()


def limiter_for(source_id: str, limits: Any = None) -> RateLimiter:
    """Shared limiter per source id (created on first use)."""
    with _registry_lock:
        lim = _registry.get(source_id)
        if lim is None:
            lim = RateLimiter.from_limits(source_id, limits)
            _registry[source_id] = lim
        return lim


def reset_limiters() -> None:
    """Forget all limiters (tests)."""
    with _registry_lock:
        _registry.clear()
