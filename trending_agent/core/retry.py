"""
trending_agent/core/retry.py

Exponential backoff + circuit breaker.

    from trending_agent.core.retry import retry_call, CircuitBreaker

    breaker = CircuitBreaker("reddit")
    resp = breaker.call(retry_call, client.get, url, max_retries=3)

Retries: network errors, timeouts, HTTP 429 and 5xx. Honors Retry-After.
A 429 without Retry-After waits at least `min_429` seconds, doubling per attempt:
short 1-2 s retries only earn more 429s from rate-limited hosts (GDELT, pypistats, news sites).
Breaker: after `threshold` failed calls in a row the source is skipped for
`cooldown` seconds, then one trial call is allowed.
"""
from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx

T = TypeVar("T")
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_SLEEP = 120.0


class RetryableHTTPError(Exception):
    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        from trending_agent.core.logging_setup import redact
        super().__init__(redact(f"HTTP {response.status_code} from {response.request.url}"))


class CircuitOpen(Exception):
    """Source is cooling down after repeated failures."""


def _retry_after(resp: httpx.Response | None) -> float | None:
    if resp is None:
        return None
    val = resp.headers.get("Retry-After")
    if not val:
        return None
    try:
        return min(float(val), MAX_SLEEP)
    except ValueError:
        return None


def backoff_delay(attempt: int, base: float = 1.5, cap: float = 60.0) -> float:
    """attempt 0,1,2... -> ~1, 1.5, 2.25 ... seconds with +/-25% jitter."""
    return min(cap, base ** attempt) * random.uniform(0.75, 1.25)


def retry_call[T](
    fn: Callable[..., T],
    *args: Any,
    max_retries: int = 3,
    base: float = 1.5,
    sleep: Callable[[float], None] = time.sleep,
    min_429: float = 10.0,
    on_retry: Callable[[int, Exception, float], None] | None = None,
    **kwargs: Any,
) -> T:
    """Call fn; retry on transient failures. Raises the last error."""
    attempt = 0
    while True:
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, httpx.Response) and result.status_code in RETRY_STATUS:
                raise RetryableHTTPError(result)
            return result
        except (httpx.TransportError, RetryableHTTPError) as e:
            if attempt >= max_retries:
                raise
            resp = e.response if isinstance(e, RetryableHTTPError) else None
            ra = _retry_after(resp)
            if ra is not None:
                delay = ra
            elif resp is not None and resp.status_code == 429:
                delay = min(MAX_SLEEP, max(backoff_delay(attempt, base), min_429 * 2 ** attempt))
            else:
                delay = backoff_delay(attempt, base)
            if on_retry:
                on_retry(attempt + 1, e, delay)
            sleep(delay)
            attempt += 1


class CircuitBreaker:
    """closed -> (threshold failures) -> open -> (cooldown) -> half-open -> closed/open."""

    def __init__(self, name: str, threshold: int = 5, cooldown: float = 900.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.name = name
        self.threshold = threshold
        self.cooldown = cooldown
        self.failures = 0
        self.opened_at: float | None = None
        self._clock = clock
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half-open" if self._clock() - self.opened_at >= self.cooldown else "open"

    def seconds_left(self) -> float:
        if self.opened_at is None:
            return 0.0
        return max(0.0, self.cooldown - (self._clock() - self.opened_at))

    def record_success(self) -> None:
        with self._lock:
            self.failures = 0
            self.opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.threshold or self.opened_at is not None:
                self.opened_at = self._clock()  # (re)open; half-open trial failed too

    def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if self.state == "open":
            raise CircuitOpen(f"{self.name}: circuit open, retry in {self.seconds_left():.0f}s")
        try:
            result = fn(*args, **kwargs)
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result


_breakers: dict[str, CircuitBreaker] = {}
_lock = threading.Lock()


def breaker_for(source_id: str, **kw: Any) -> CircuitBreaker:
    """Shared breaker per source id."""
    with _lock:
        if source_id not in _breakers:
            _breakers[source_id] = CircuitBreaker(source_id, **kw)
        return _breakers[source_id]
