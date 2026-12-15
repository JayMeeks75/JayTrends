"""
trending_agent/collectors/base.py

BaseCollector: fetch() -> list[Signal].

A collector only implements fetch(). The base class gives it:
  - a shared httpx client with the project User-Agent
  - per-source rate limiting, retries with backoff, and a circuit breaker
  - signal() helper that fills source/category/region/lang
  - run() that never raises: returns a CollectResult with signals or the error

    @register("hackernews")
    class HackerNewsCollector(BaseCollector):
        def fetch(self) -> list[Signal]:
            ids = self.get_json("https://hacker-news.firebaseio.com/v0/topstories.json")
            ...
            return [self.signal(native_id=str(i), title=..., url=..., metrics={...})]
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Self

import httpx

from trending_agent.core.config import Settings, SourceConfig, get_settings
from trending_agent.core.logging_setup import get_logger, redact
from trending_agent.core.models import Signal, utcnow
from trending_agent.core.rate_limiter import RateLimiter, limiter_for
from trending_agent.core.retry import (
    CircuitBreaker,
    CircuitOpen,
    breaker_for,
    retry_call,
)


@dataclass
class CollectResult:
    source: str
    category: str
    started_at: datetime
    elapsed: float = 0.0
    signals: list[Signal] = field(default_factory=list)
    status: str = "ok"               # ok | skipped | error | circuit_open
    error: str = ""
    requests: int = 0

    @property
    def count(self) -> int:
        return len(self.signals)


class BaseCollector(ABC):
    type_name: str = "base"          # set by @register

    def __init__(self, cfg: SourceConfig, settings: Settings | None = None,
                 client: httpx.Client | None = None) -> None:
        self.cfg = cfg
        self.settings = settings or get_settings()
        self.log = get_logger(f"collectors.{cfg.id}")
        self.limiter: RateLimiter = limiter_for(cfg.id, cfg.rate_limit)
        self.breaker: CircuitBreaker = breaker_for(cfg.id)
        self._client = client
        self._owns_client = client is None
        self.requests = 0

    # ------------------------------------------------------------ to implement
    @abstractmethod
    def fetch(self) -> list[Signal]:
        """Return signals for one collection pass. May raise; run() catches it."""

    # ------------------------------------------------- optional: history
    def supports_history(self) -> bool:
        """True if history(day) can load a past day (used by `trend backfill`)."""
        return False

    def history(self, day) -> list[Signal]:
        """Signals for one past UTC day, as the live fetch would have seen them. Optional."""
        raise NotImplementedError(f"{self.type_name} has no history")

    # ------------------------------------------------------------- properties
    @property
    def id(self) -> str:
        return self.cfg.id

    @property
    def params(self) -> dict[str, Any]:
        return self.cfg.params

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                timeout=self.cfg.timeout or self.settings.http.timeout,
                headers={"User-Agent": self.settings.user_agent},
                follow_redirects=True,
            )
        return self._client

    def key(self, env_name: str) -> str:
        return self.cfg.key(env_name)

    # ---------------------------------------------------------------- http
    def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """Rate-limited, retried request. Raises httpx.HTTPStatusError on 4xx/5xx."""

        def _once() -> httpx.Response:
            self.limiter.acquire()
            self.requests += 1
            return self.client.request(method, url, **kw)

        def _on_retry(n: int, err: Exception, delay: float) -> None:
            self.log.info("retry %d for %s in %.1fs (%s)", n, redact(url), delay, redact(str(err)))

        resp = retry_call(
            _once,
            max_retries=self.settings.http.max_retries,
            base=self.settings.http.backoff_base,
            min_429=self.settings.http.rate_limit_wait,
            on_retry=_on_retry,
        )
        resp.raise_for_status()
        return resp

    def get(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("GET", url, **kw)

    def get_json(self, url: str, **kw: Any) -> Any:
        return self.get(url, **kw).json()

    def post_json(self, url: str, **kw: Any) -> Any:
        return self.request("POST", url, **kw).json()

    # -------------------------------------------------------------- signals
    def signal(self, native_id: str = "", url: str = "", **kw: Any) -> Signal:
        """Build a Signal pre-filled with this source's id/category/region/lang."""
        kw.setdefault("region", self.cfg.region)
        if self.cfg.lang:
            kw.setdefault("lang", self.cfg.lang)
        return Signal.build(self.cfg.id, self.cfg.category, native_id=native_id, url=url, **kw)

    # ------------------------------------------------------------------ run
    def run(self) -> CollectResult:
        """One pass. Never raises."""
        result = CollectResult(source=self.cfg.id, category=str(self.cfg.category), started_at=utcnow())
        t0 = time.perf_counter()
        missing = self.cfg.missing_keys()
        try:
            if not self.cfg.enabled:
                result.status, result.error = "skipped", "disabled in config"
            elif missing:
                result.status, result.error = "skipped", f"missing keys: {', '.join(missing)}"
            else:
                result.signals = self.breaker.call(self.fetch) or []
        except CircuitOpen as e:
            result.status, result.error = "circuit_open", str(e)
        except httpx.HTTPStatusError as e:
            result.status, result.error = "error", f"HTTP {e.response.status_code}: {e.request.url}"
        except Exception as e:
            result.status, result.error = "error", f"{type(e).__name__}: {e}"
            self.log.debug("fetch failed", exc_info=True)
        result.error = redact(result.error)          # errors are logged and stored in source_runs
        result.elapsed = time.perf_counter() - t0
        result.requests = self.requests

        if result.status == "ok":
            self.log.info("%d signals in %.1fs (%d requests)", result.count, result.elapsed, result.requests)
        elif result.status == "skipped":
            self.log.debug("skipped: %s", result.error)
        else:
            self.log.warning("%s: %s", result.status, result.error)
        return result

    # --------------------------------------------------------------- state
    kv_store = None                  # tests inject a StateStore here

    @property
    def kv(self):
        """Small persistent key/value store (cursors, previous counts). Keys are prefixed with the source id."""
        if BaseCollector.kv_store is None:
            from trending_agent.storage.db import get_state
            BaseCollector.kv_store = get_state()
        return BaseCollector.kv_store

    def kv_get(self, key: str, default: Any = None) -> Any:
        return self.kv.get(f"{self.cfg.id}:{key}", default)

    def kv_set(self, key: str, value: Any) -> None:
        self.kv.set(f"{self.cfg.id}:{key}", value)

    def watchlist(self, key: str) -> list[str]:
        """A list from config/watchlists.yaml (plain strings or {term: ...} entries)."""
        from trending_agent.core.config import load_yaml
        out = []
        for entry in (load_yaml("watchlists", default={}) or {}).get(key, []) or []:
            name = entry.get("term") if isinstance(entry, dict) else entry
            if name:
                out.append(str(name))
        return out

    def today(self) -> str:
        from datetime import datetime
        return datetime.now(UTC).date().isoformat()

    # ------------------------------------------------------------- cleanup
    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<{type(self).__name__} id={self.cfg.id} type={self.type_name}>"
