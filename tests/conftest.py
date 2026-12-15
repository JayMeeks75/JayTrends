"""
tests/conftest.py

Shared pytest fixtures.

Nothing here touches the network or your real data folder:
  - `settings`  : Settings with every path under a temp dir, no retries/backoff
  - `state`     : a temp StateStore (SQLite)
  - `router`    : fake HTTP server; register URL patterns -> responses
  - `make_cfg`  : build a SourceConfig quickly
  - `collect`   : build + run a collector against the router in one call
  - `fixture_text` / `fixture_json` : load files from tests/fixtures/

Example:
    def test_hn(router, collect, fixture_json):
        router.add(r"topstories\\.json", json=[1])
        router.add(r"item/1\\.json", json={"id": 1, "type": "story", "title": "x", "time": 0})
        result = collect("hackernews", params={"lists": ["topstories"]})
        assert result.status == "ok"
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # tests run even before `pip install -e .`

from trending_agent.core import rate_limiter, retry
from trending_agent.core.config import Paths, Settings, SourceConfig

FIXTURES = Path(__file__).parent / "fixtures"


# ----------------------------------------------------------------- files ---

@pytest.fixture
def fixture_text() -> Callable[..., str]:
    def load(name: str, **subs: str) -> str:
        text = (FIXTURES / name).read_text(encoding="utf-8")
        for k, v in subs.items():
            text = text.replace("{" + k + "}", v)
        return text
    return load


@pytest.fixture
def fixture_json(fixture_text) -> Callable[..., Any]:
    def load(name: str, **subs: str) -> Any:
        return json.loads(fixture_text(name, **subs))
    return load


# -------------------------------------------------------------- isolation ---

@pytest.fixture(autouse=True)
def _reset_shared_state(tmp_path):
    """Limiters and circuit breakers are shared per source id; reset between tests.
    Collectors get a temp key/value store so nothing touches the real data folder."""
    from trending_agent.collectors.base import BaseCollector
    from trending_agent.storage.db import StateStore
    rate_limiter.reset_limiters()
    retry._breakers.clear()
    import trending_agent.storage.db as dbmod
    kv = StateStore(tmp_path / "kv.sqlite")
    BaseCollector.kv_store = kv
    old_state, dbmod._state = dbmod._state, kv        # get_state() -> temp store too
    yield
    dbmod._state = old_state
    BaseCollector.kv_store = None
    kv.close()
    rate_limiter.reset_limiters()
    retry._breakers.clear()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings()
    s.paths = Paths(
        data_dir=tmp_path / "data",
        raw_dir=tmp_path / "data/raw",
        db_path=tmp_path / "data/db/test.duckdb",
        state_db=tmp_path / "data/db/state.sqlite",
        reports_dir=tmp_path / "data/reports",
        logs_dir=tmp_path / "data/logs",
    )
    s.http.max_retries = 0
    s.http.backoff_base = 0.01
    return s


@pytest.fixture
def state(tmp_path: Path):
    from trending_agent.storage.db import StateStore
    st = StateStore(tmp_path / "state.sqlite")
    yield st
    st.close()


@pytest.fixture
def env(monkeypatch) -> Callable[..., None]:
    """env(GITHUB_TOKEN="x") sets keys for one test; removed afterwards."""
    def set_env(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(k, v)
    return set_env


# ------------------------------------------------------------ fake server ---

class Router:
    """Fake HTTP server for httpx.MockTransport. First matching route wins."""

    def __init__(self) -> None:
        self.routes: list[tuple[str | None, re.Pattern, Callable[[httpx.Request], httpx.Response]]] = []
        self.calls: list[httpx.Request] = []

    def add(self, pattern: str, *, method: str | None = None, status: int = 200, json: Any = None,
            text: str | None = None, content: bytes | None = None, headers: dict | None = None,
            handler: Callable[[httpx.Request], httpx.Response] | None = None) -> Router:
        if handler is None:
            def handler(_req: httpx.Request, status=status, json=json, text=text, content=content,
                        headers=headers) -> httpx.Response:
                if json is not None:
                    return httpx.Response(status, json=json, headers=headers)
                if content is not None:
                    return httpx.Response(status, content=content, headers=headers)
                return httpx.Response(status, text=text or "", headers=headers)
        self.routes.append((method.upper() if method else None, re.compile(pattern), handler))
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        for method, pattern, handler in self.routes:
            if (method is None or method == request.method) and pattern.search(url):
                return handler(request)
        return httpx.Response(404, text=f"no fake route for {request.method} {url}")

    def count(self, pattern: str) -> int:
        rx = re.compile(pattern)
        return sum(1 for c in self.calls if rx.search(str(c.url)))

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture
def router() -> Router:
    return Router()


# --------------------------------------------------------- source helpers ---

@pytest.fixture
def make_cfg() -> Callable[..., SourceConfig]:
    def build(type_: str, id: str | None = None, category: str = "social", **kw: Any) -> SourceConfig:
        return SourceConfig(id=id or f"test_{type_}", type=type_, category=category, **kw)
    return build


@pytest.fixture
def collect(router, settings, make_cfg):
    """collect('hackernews', params={...}) -> CollectResult (runs against `router`)."""
    from trending_agent.core import registry

    def run(type_: str, collector_out: list | None = None, **cfg_kw: Any):
        cfg = make_cfg(type_, **cfg_kw)
        c = registry.build(cfg, settings=settings, client=router.client)
        if collector_out is not None:
            collector_out.append(c)
        return c.run()
    return run
