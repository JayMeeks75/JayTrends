"""The sources added in the 5-star pass, run from their real config entries against saved responses."""
from __future__ import annotations

import json

import httpx

from trending_agent.core import registry
from trending_agent.core.config import load_sources


def _cfg(source_id):
    return next(s for s in load_sources(enabled_only=False) if s.id == source_id)


def _run(source_id, router, settings):
    return registry.build(_cfg(source_id), settings=settings, client=router.client).run()


def test_polymarket_events(router, settings, fixture_json):
    router.add(r"gamma-api\.polymarket\.com/events", json=fixture_json("polymarket_events.json"))
    r = _run("polymarket_events", router, settings)
    assert r.status == "ok" and len(r.signals) == 3
    s = r.signals[0]
    assert s.title == "Fed Decision in December?"
    assert s.url == "https://polymarket.com/event/fed-decision-in-december-20260729232808632"
    assert s.metrics["volume_24h"] > 6_000_000 and s.metrics["rank"] == 1.0
    assert s.category == "finance"


def test_alphavantage_most_active(router, settings, fixture_json, env):
    env(ALPHAVANTAGE_API_KEY="k123")
    seen = {}

    def handler(req):
        seen.update(req.url.params)
        return httpx.Response(200, json=fixture_json("alphavantage_movers.json"))

    router.add(r"alphavantage\.co/query", handler=handler)
    r = _run("alphavantage_most_active", router, settings)
    assert r.status == "ok" and seen["apikey"] == "k123" and seen["function"] == "TOP_GAINERS_LOSERS"
    assert [s.title for s in r.signals] == ["TPST", "FCHL", "SNXX"]
    assert r.signals[0].metrics["volume"] == 337496438
    assert r.signals[0].url == "https://finance.yahoo.com/quote/TPST"


def test_producthunt_today(router, settings, fixture_json, env):
    env(PRODUCTHUNT_TOKEN="tok")
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=fixture_json("producthunt_posts.json"))

    router.add(r"api\.producthunt\.com/v2/api/graphql", handler=handler)
    r = _run("producthunt_today", router, settings)
    assert r.status == "ok" and seen["auth"] == "Bearer tok" and "posts(" in seen["body"]["query"]
    assert [s.title for s in r.signals] == ["Acme Notes", "Pixel Pal"]
    assert r.signals[0].metrics["votes"] == 412 and r.signals[0].category == "commerce"


def test_new_key_sources_skip_without_keys(router, settings, monkeypatch):
    monkeypatch.delenv("ALPHAVANTAGE_API_KEY", raising=False)
    monkeypatch.delenv("PRODUCTHUNT_TOKEN", raising=False)
    for sid in ("alphavantage_most_active", "producthunt_today"):
        assert _run(sid, router, settings).status != "ok"
