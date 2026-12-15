"""
tests/test_collectors.py

Collector tests against recorded fixtures (tests/fixtures/). No network.

    pytest tests/test_collectors.py -q
"""
from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from trending_agent.collectors.base import BaseCollector
from trending_agent.core import registry
from trending_agent.core.config import load_sources
from trending_agent.core.registry import register

NOW = datetime.now(UTC)
RFC822_NOW = NOW.strftime("%a, %d %b %Y %H:%M:%S +0000")


# ===================================================================== core ==

def test_all_collector_types_registered():
    assert {"rss", "json_api", "reddit", "hackernews", "wikipedia", "github", "gdelt"} <= set(registry.types())


def test_every_enabled_source_has_a_collector():
    """Catches typos in config/sources/*.yaml and sources enabled too early."""
    known = set(registry.types())
    missing = [f"{s.id} (type: {s.type})" for s in load_sources() if s.type not in known]
    assert not missing, f"enabled sources with no collector: {missing}"


def test_source_ids_unique_and_valid():
    sources = load_sources(enabled_only=False)
    ids = [s.id for s in sources]
    assert len(ids) == len(set(ids))


@register("test_boom")
class _Boom(BaseCollector):
    def fetch(self):
        return self.get_json("https://boom.test/x")


def test_missing_key_is_skipped(collect, monkeypatch):
    monkeypatch.delenv("NOT_A_REAL_KEY", raising=False)
    r = collect("test_boom", auth_env=["NOT_A_REAL_KEY"])
    assert r.status == "skipped" and "NOT_A_REAL_KEY" in r.error


def test_disabled_is_skipped(collect):
    assert collect("test_boom", enabled=False).status == "skipped"


def test_http_error_reported_not_raised(router, collect):
    router.add(r"boom\.test", status=500)
    r = collect("test_boom")
    assert r.status == "error" and "500" in r.error


def test_circuit_opens_after_repeated_failures(router, collect):
    router.add(r"boom\.test", status=404)
    results = [collect("test_boom") for _ in range(6)]
    assert [r.status for r in results[:5]] == ["error"] * 5
    assert results[5].status == "circuit_open"
    assert router.count(r"boom\.test") == 5  # 6th run never hit the server


def test_retry_then_success(router, collect, settings):
    settings.http.max_retries = 2
    calls = {"n": 0}

    def flaky(_req):
        calls["n"] += 1
        return httpx.Response(503, headers={"Retry-After": "0"}) if calls["n"] < 3 else httpx.Response(200, json=[])

    router.add(r"boom\.test", handler=flaky)
    r = collect("test_boom")
    assert r.status == "ok" and calls["n"] == 3


# ====================================================================== rss ==

def test_rss_parses_and_filters_old(router, collect, fixture_text):
    router.add(r"feed\.example\.com/rss", text=fixture_text("rss_sample.xml", NOW=RFC822_NOW))
    r = collect("rss", url="https://feed.example.com/rss", category="news", params={"name": "sample"})
    assert r.status == "ok"
    assert len(r.signals) == 1                     # old 2024 item dropped
    s = r.signals[0]
    assert s.source == "rss_sample"
    assert s.title == "Chipmaker unveils 2nm & AI accelerator"
    assert s.text == "The new accelerator ships next year."
    assert s.metrics["comments"] == 42
    assert s.lang == "en-us" or s.lang.startswith("en")


def test_rss_atom_feed(router, collect, fixture_text):
    router.add(r"atom\.example\.org", text=fixture_text("atom_sample.xml", NOW_ISO=NOW.isoformat()))
    r = collect("rss", url="https://atom.example.org/feed", category="news")
    assert r.status == "ok" and r.signals[0].url == "https://atom.example.org/q1"
    assert "100 km" in r.signals[0].text


def test_rss_one_bad_feed_does_not_stop_others(router, collect, fixture_text):
    router.add(r"good\.example", text=fixture_text("rss_sample.xml", NOW=RFC822_NOW))
    router.add(r"bad\.example", status=500)
    out = []
    r = collect("rss", collector_out=out, category="news", params={"feeds": [
        {"name": "good", "url": "https://good.example/rss"},
        {"name": "bad", "url": "https://bad.example/rss"},
    ]})
    assert r.status == "ok" and len(r.signals) == 1
    assert len(out[0].feed_errors) == 1 and out[0].feed_errors[0].startswith("bad")


def test_rss_all_feeds_bad_is_error(router, collect):
    router.add(r"bad\.example", status=500)
    r = collect("rss", category="news", params={"feeds": ["https://bad.example/a", "https://bad.example/b"]})
    assert r.status == "error" and "all 2 feeds failed" in r.error


def test_news_rss_feed_list_is_valid():
    from trending_agent.core.config import load_yaml
    feeds = load_yaml("feeds/news_rss")["feeds"]
    assert len(feeds) >= 50
    names = [f["name"] for f in feeds]
    assert len(names) == len(set(names)), "duplicate feed names"
    assert all(f["url"].startswith("https://") for f in feeds)


# ================================================================= json_api ==

def test_json_api_mapping_env_and_rank(router, collect, fixture_json, env):
    env(GUARDIAN_API_KEY="abc123")
    seen = {}

    def handler(req):
        seen["key"] = req.url.params.get("api-key")
        return httpx.Response(200, json=fixture_json("guardian_search.json"))

    router.add(r"content\.guardianapis\.com", handler=handler)
    r = collect("json_api", category="news", url="https://content.guardianapis.com/search",
                auth_env=["GUARDIAN_API_KEY"], params={
                    "query": {"api-key": "${GUARDIAN_API_KEY}"},
                    "items_path": "$.response.results",
                    "mapping": {"native_id": "$.id", "title": "$.webTitle", "url": "$.webUrl",
                                "text": "$.fields.trailText", "published_at": "$.webPublicationDate",
                                "metrics.rank": "@rank"}})
    assert r.status == "ok" and seen["key"] == "abc123"
    assert [s.metrics["rank"] for s in r.signals] == [1.0, 2.0]
    assert r.signals[0].text == "Funding round led by sovereign funds"
    assert r.signals[0].published_at == datetime(2026, 11, 27, 9, 30, tzinfo=UTC)


def test_json_api_iterate_and_daily_ids(router, collect, fixture_json):
    router.add(r"last-day/react", json=fixture_json("npm_point.json"))
    router.add(r"last-day/missing-pkg", status=404)
    params = {"iterate": ["react", "missing-pkg"], "id_per": "day", "title_template": "npm {package}",
              "url_template": "https://www.npmjs.com/package/{package}",
              "mapping": {"native_id": "$.package", "title": "$.package", "metrics.downloads": "$.downloads"}}
    r = collect("json_api", category="developer",
                url="https://api.npmjs.org/downloads/point/last-day/{item}", params=params)
    assert r.status == "ok" and len(r.signals) == 1          # missing package logged, not fatal
    s = r.signals[0]
    assert s.title == "npm react" and s.metrics["downloads"] == 31234567
    assert s.url == "https://www.npmjs.com/package/react"
    r2 = collect("json_api", category="developer",
                 url="https://api.npmjs.org/downloads/point/last-day/{item}", params=params)
    assert r2.signals[0].id == s.id                          # same day -> same id (deduped)


def test_json_api_requires_mapping(collect):
    r = collect("json_api", url="https://x.test")
    assert r.status == "error" and "mapping" in r.error


# =================================================================== reddit ==

def test_reddit_listing(router, collect, fixture_json, env):
    env(REDDIT_CLIENT_ID="id", REDDIT_CLIENT_SECRET="secret", REDDIT_USER_AGENT="trending-agent/0.1 by tester")
    from trending_agent.collectors import reddit
    reddit._token.update(value=None, expires=0)
    router.add(r"api/v1/access_token", method="POST", json=fixture_json("reddit_token.json"))
    seen = {}

    def listing(req):
        seen["auth"] = req.headers.get("Authorization")
        seen["path"] = req.url.path
        return httpx.Response(200, json=fixture_json("reddit_listing.json"))

    router.add(r"oauth\.reddit\.com/r/", handler=listing)
    kw = dict(auth_env=["REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT"],
              params={"subreddits": ["technology", "r/programming"], "listing": "rising"})
    r = collect("reddit", **kw)
    assert r.status == "ok"
    assert seen["auth"] == "bearer test-token" and seen["path"] == "/r/technology+programming/rising"
    titles = [s.title for s in r.signals]
    assert titles == ["New solid-state battery hits 1,000 cycles", "Python 3.15 released"]  # sticky + nsfw dropped
    assert r.signals[0].metrics["score"] == 4521
    assert r.signals[0].url.startswith("https://www.reddit.com/r/technology/")
    collect("reddit", **kw)
    assert router.count(r"access_token") == 1      # token reused


def test_reddit_bad_listing(collect, env):
    env(REDDIT_CLIENT_ID="a", REDDIT_CLIENT_SECRET="b", REDDIT_USER_AGENT="c")
    r = collect("reddit", params={"subreddits": ["x"], "listing": "controversial"})
    assert r.status == "error" and "listing" in r.error


# =============================================================== hackernews ==

def test_hackernews(router, collect, fixture_json):
    items = fixture_json("hn_items.json")
    router.add(r"topstories\.json", json=fixture_json("hn_topstories.json"))
    router.add(r"newstories\.json", json=fixture_json("hn_newstories.json"))
    router.add(r"/item/\d+\.json", handler=lambda req: httpx.Response(
        200, json=items.get(req.url.path.rsplit("/", 1)[1].removesuffix(".json"))))
    r = collect("hackernews", params={"lists": ["topstories", "newstories"], "limit": 10, "workers": 2})
    assert r.status == "ok"
    by_id = {s.metrics.get("rank"): s for s in r.signals}
    assert len(r.signals) == 3                                   # dead 104 dropped
    assert by_id[1.0].title.startswith("Show HN") and by_id[1.0].metrics["score"] == 312
    ask = next(s for s in r.signals if s.title.startswith("Ask HN"))
    assert ask.url == "https://news.ycombinator.com/item?id=102"   # no url -> HN link


def test_hackernews_unknown_list(collect):
    r = collect("hackernews", params={"lists": ["hotstories"]})
    assert r.status == "error"


# ================================================================ wikipedia ==

def test_wikipedia_top_falls_back_a_day(router, collect, fixture_json):
    yday = (NOW.date() - timedelta(days=1)).strftime("%Y/%m/%d")
    router.add(re_escape(yday), status=404)                     # yesterday not published yet
    router.add(r"pageviews/top/en\.wikipedia", json=fixture_json("wikipedia_top.json"))
    r = collect("wikipedia", category="search", params={"projects": ["en.wikipedia"], "top_n": 10})
    assert r.status == "ok"
    assert [s.title for s in r.signals] == ["Thanksgiving", "Wicked: For Good", "Café Society"]
    assert [s.metrics["rank"] for s in r.signals] == [1.0, 2.0, 3.0]
    assert r.signals[0].url == "https://en.wikipedia.org/wiki/Thanksgiving"
    assert router.count(r"pageviews/top") == 2


def test_wikipedia_article_views(router, settings, make_cfg, fixture_json):
    from trending_agent.collectors.wikipedia import WikipediaCollector
    router.add(r"per-article/en\.wikipedia/all-access/user/Thanksgiving", json=fixture_json("wikipedia_article.json"))
    c = WikipediaCollector(make_cfg("wikipedia", category="search"), settings=settings, client=router.client)
    rows = c.article_views("en.wikipedia", "Thanksgiving", NOW.date() - timedelta(days=3), NOW.date())
    assert rows[-1][1] == 812000 and str(rows[0][0]) == "2026-11-24"


def re_escape(s: str) -> str:
    import re
    return re.escape(s)


# =================================================================== github ==

def test_github_search_and_star_delta(router, collect, fixture_text, env, state):
    from trending_agent.collectors.github import GitHubCollector
    GitHubCollector.state = state
    env(GITHUB_TOKEN="ghp_test")
    subs = {"CREATED_2D": (NOW - timedelta(days=2)).isoformat(), "CREATED_5D": (NOW - timedelta(days=5)).isoformat()}
    body = fixture_text("github_search.json", **subs)
    router.add(r"api\.github\.com/search/repositories", text=body,
               headers={"Content-Type": "application/json", "X-RateLimit-Remaining": "25"})
    kw = dict(category="developer", auth_env=["GITHUB_TOKEN"],
              params={"created_within_days": 7, "min_stars": 20, "per_page": 100, "pages": 2})
    r = collect("github", **kw)
    assert r.status == "ok" and len(r.signals) == 2
    top = next(s for s in r.signals if s.title == "alice/tinyvec")
    assert top.metrics["stars"] == 1200 and 550 < top.metrics["stars_per_day"] < 650
    assert top.metrics["stars_delta"] == 0                      # first sighting
    assert "Topics: vector-database" in top.text
    req = router.calls[0]
    assert req.headers["Authorization"] == "Bearer ghp_test" and "created:>=" in req.url.params["q"]

    # second run: 100 more stars
    router.routes.clear()
    router.add(r"api\.github\.com/search/repositories",
               text=body.replace('"stargazers_count": 1200', '"stargazers_count": 1300'),
               headers={"Content-Type": "application/json"})
    r2 = collect("github", **kw)
    top2 = next(s for s in r2.signals if s.title == "alice/tinyvec")
    assert top2.metrics["stars_delta"] == 100 and top2.metrics["stars_delta_ph"] > 0
    assert top2.id == top.id                                   # same day -> same id
    GitHubCollector.state = None


# ==================================================================== gdelt ==

def _gkg_zip(fixture_text) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("20261127220000.gkg.csv", fixture_text("gdelt_gkg_sample.tsv"))
    return buf.getvalue()


def test_gdelt_gkg(router, collect, fixture_text, state):
    from trending_agent.collectors.gdelt import GDELTCollector
    GDELTCollector.state = state
    router.add(r"lastupdate\.txt", text=fixture_text("gdelt_lastupdate.txt"))
    router.add(r"\.gkg\.csv\.zip", content=_gkg_zip(fixture_text))
    r = collect("gdelt", category="news", params={"mode": "gkg"})
    assert r.status == "ok"
    assert len(r.signals) == 2                                   # row with no names + broken line skipped
    a = r.signals[0]
    assert a.title == "Nvidia shares jump on AI demand"
    assert "People: jensen huang; sam altman" in a.text and "Organizations: nvidia; openai" in a.text
    assert "tech ai" in a.text and "tax_" not in a.text.lower()
    assert a.region == "US" and a.metrics["tone"] == -1.25
    assert r.signals[1].region == "DE"                           # FIPS GM -> ISO DE
    assert r.signals[1].title == "beispiel.de"                   # no page title -> source name

    r2 = collect("gdelt", category="news", params={"mode": "gkg"})
    assert r2.status == "ok" and r2.count == 0                   # same file not re-read
    assert router.count(r"\.gkg\.csv\.zip") == 1
    GDELTCollector.state = None


def test_gdelt_gkg_file_not_uploaded_yet(router, collect, fixture_text, state):
    from trending_agent.collectors.gdelt import GDELTCollector
    GDELTCollector.state = state
    router.add(r"lastupdate\.txt", text=fixture_text("gdelt_lastupdate.txt"))
    router.add(r"\.gkg\.csv\.zip", status=404)
    r = collect("gdelt", category="news", params={"mode": "gkg"})
    assert r.status == "ok" and r.count == 0
    assert state.get("gdelt:last_gkg:test_gdelt") is None        # not marked done -> retried next run
    GDELTCollector.state = None


def test_gdelt_doc(router, collect, fixture_json):
    router.add(r"api/v2/doc/doc", json=fixture_json("gdelt_doc.json"))
    r = collect("gdelt", category="news", params={"mode": "doc", "queries": ["ai act"], "timespan": "1h"})
    assert r.status == "ok" and len(r.signals) == 2
    assert r.signals[0].title == "EU AI Act enforcement begins"
    assert r.signals[0].published_at == datetime(2026, 11, 27, 21, 30, tzinfo=UTC)
    assert router.calls[0].url.params["mode"] == "artlist"


def test_gdelt_bad_mode(collect):
    assert collect("gdelt", params={"mode": "events"}).status == "error"


@pytest.mark.parametrize("mode", ["doc"])
def test_gdelt_doc_needs_queries(collect, mode):
    r = collect("gdelt", params={"mode": mode})
    assert r.status == "error" and "queries" in r.error
