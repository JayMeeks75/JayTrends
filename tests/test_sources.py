"""
tests/test_sources.py

Collectors added in Weeks 4-5: package registries, Hugging Face, Mastodon, Steam, Apple
charts, crypto, SEC EDGAR, academic, government, Twitch, Telegram, CSV and scrape.
All run against recorded responses in tests/fixtures/ (no network).
"""
from __future__ import annotations

import httpx
import pytest

from trending_agent.core.config import load_sources


def _ids(r):
    return [s.title for s in r.signals]


# ============================================================ configuration ==

def test_every_source_config_loads_and_has_a_collector():
    from trending_agent.core import registry
    sources = load_sources(enabled_only=False)
    known = set(registry.types())
    assert len(sources) >= 55
    missing = {c.id for c in sources if c.enabled and c.type not in known}
    assert missing == set()
    cats = {str(c.category) for c in sources if c.enabled}
    assert {"news", "search", "social", "developer", "charts", "academic", "finance", "government",
            "jobs_economy", "local_events"} <= cats
    assert all(not c.enabled for c in sources if c.tier == "SCRAPE")     # scrape stays off by default


# ======================================================== package registries ==

def test_npm_downloads_and_growth(router, collect, monkeypatch):
    router.add(r"downloads/point/last-day/react", json={"downloads": 1000, "package": "react"})
    router.add(r"downloads/point/last-day/nope", status=404)
    router.add(r"downloads/point/last-day/vue", status=500)
    kw = dict(category="developer", params={"registry": "npm", "packages": ["react", "nope", "vue"]})
    r = collect("package_registry", **kw)
    assert r.status == "ok" and _ids(r) == ["react"]
    assert r.signals[0].metrics == {"downloads": 1000} and r.signals[0].url == "https://www.npmjs.com/package/react"
    router.routes.clear()
    router.add(r"downloads/point/last-day/react", json={"downloads": 1250})
    r2 = collect("package_registry", category="developer", params={"registry": "npm", "packages": ["react"]})
    assert r2.signals[0].metrics["growth"] == pytest.approx(0.25)


def test_pypi_crates_docker(router, collect, fixture_json):
    router.add(r"pypistats\.org/api/packages/fastapi", json=fixture_json("pypi_recent.json"))
    router.add(r"crates\.io/api/v1/crates/tokio", json=fixture_json("crates_crate.json"))
    router.add(r"hub\.docker\.com/v2/repositories/library/python", json=fixture_json("docker_repo.json"))
    p = collect("package_registry", category="developer", params={"registry": "pypi", "packages": ["fastapi"]})
    assert p.signals[0].metrics["downloads"] > 0 and "downloads_week" in p.signals[0].metrics
    c = collect("package_registry", category="developer", params={"registry": "crates", "packages": ["tokio"]})
    assert c.signals[0].title == "tokio" and c.signals[0].text
    d = collect("package_registry", category="developer", params={"registry": "docker", "packages": ["python"]})
    assert d.signals[0].title == "python" and d.signals[0].url == "https://hub.docker.com/_/python"
    assert d.signals[0].metrics["downloads"] > 1e9


def test_package_registry_all_failing_is_an_error(router, collect):
    router.add(r"pypistats", status=429)
    r = collect("package_registry", category="developer", params={"registry": "pypi", "packages": ["a", "b"]})
    assert r.status == "error" and "all 2 packages failed" in r.error


def test_package_registry_reads_watchlist(router, collect):
    router.add(r"downloads/point/last-day/", json={"downloads": 5})
    r = collect("package_registry", category="developer", params={"registry": "npm", "packages_from": "npm_packages"})
    assert r.count >= 5 and "react" in _ids(r)


# =============================================================== huggingface ==

def test_huggingface(router, collect, fixture_json):
    router.add(r"huggingface\.co/api/models", json=fixture_json("hf_models.json"))
    router.add(r"huggingface\.co/api/spaces", json=fixture_json("hf_spaces.json"))
    r = collect("huggingface", category="developer", params={"kinds": ["models", "spaces"], "limit": 2})
    assert r.status == "ok" and r.count == 3
    m = r.signals[0]
    assert m.title == "thinkingmachines/Inkling-2-Mini" and m.url == "https://huggingface.co/thinkingmachines/Inkling-2-Mini"
    assert "Task: image-text-to-text" in m.text and "region:us" not in m.text and "license:" not in m.text
    assert m.metrics["likes"] == 6470 and m.metrics["rank"] == 1
    assert r.signals[2].url.startswith("https://huggingface.co/spaces/")
    assert router.calls[0].url.params["sort"] == "trendingScore"


# ================================================================== mastodon ==

def test_mastodon(router, collect, fixture_json):
    router.add(r"/trends/tags", json=fixture_json("mastodon_tags.json"))
    router.add(r"/trends/links", json=fixture_json("mastodon_links.json"))
    router.add(r"/trends/statuses", json=fixture_json("mastodon_statuses.json"))
    r = collect("mastodon", category="social", params={"instances": ["mastodon.social"]})
    assert r.status == "ok"
    tags = [s for s in r.signals if s.title.startswith("#")]
    assert [t.title for t in tags] == ["#OverIndulgeAMovie", "#FensterFreitag"] and tags[0].metrics["uses"] == 10
    links = [s for s in r.signals if s.url.startswith("https://www.theguardian.com")]
    assert len(links) == 1 and "(The Guardian)" in links[0].text
    posts = [s for s in r.signals if not s.title.startswith("#") and not s.url]
    assert len(posts) == 1                                           # the 'tiny' post is skipped
    assert "Mahna Mahna" in posts[0].text and "<p>" not in posts[0].text and "&#39;" not in posts[0].text
    assert "someone" not in posts[0].text + posts[0].url                # no account stored


def test_mastodon_one_instance_down(router, collect, fixture_json):
    router.add(r"good\.example/api/v1/trends/tags", json=fixture_json("mastodon_tags.json"))
    router.add(r"bad\.example", status=503)
    r = collect("mastodon", category="social", params={"instances": ["good.example", "bad.example"], "kinds": ["tags"]})
    assert r.status == "ok" and r.count == 2
    router.routes.clear()
    router.add(r".", status=503)
    assert collect("mastodon", category="social", params={"instances": ["bad.example"], "kinds": ["tags"]}).status == "error"


# ===================================================================== steam ==

def test_steam(router, collect, fixture_json):
    router.add(r"steamspy\.com/api\.php\?request=top100in2weeks", json=fixture_json("steamspy_top.json"))
    router.add(r"GetMostPlayedGames", json=fixture_json("steam_most_played.json"))
    router.add(r"request=appdetails&appid=578080", json={"appid": 578080, "name": "PUBG: BATTLEGROUNDS"})
    r = collect("steam", category="charts", params={"lists": ["top100in2weeks", "most_played"], "limit": 3})
    assert r.status == "ok"
    spy = r.signals[:3]
    assert [s.title for s in spy] == ["Counter-Strike: Global Offensive", "Dota 2", "Team Fortress 2"]   # by players
    mp = r.signals[3:]
    assert [s.title for s in mp] == ["Counter-Strike: Global Offensive", "PUBG: BATTLEGROUNDS", "Dota 2"]
    assert mp[1].metrics["rank_change"] == 1 and mp[0].url == "https://store.steampowered.com/app/730/"
    assert router.count("appdetails") == 1                       # names already known from SteamSpy are cached


# ============================================================== apple charts ==

def test_apple_charts(router, collect):
    feed = {"feed": {"results": [
        {"id": "1", "name": "ChatGPT", "artistName": "OpenAI", "url": "https://apps.apple.com/us/app/chatgpt/id1",
         "releaseDate": "2023-05-18", "genres": [{"name": "Productivity"}]},
        {"id": "2", "name": "Threads", "artistName": "Instagram, Inc."}, {"id": "3"}]}}
    router.add(r"/us/apps/top-free/50/apps\.json", json=feed)
    router.add(r"/us/music/most-played/50/songs\.json", status=403)
    r = collect("apple_charts", category="charts",
                params={"countries": ["us"], "charts": ["apps/top-free/apps", "music/most-played/songs"]})
    assert r.status == "ok" and _ids(r) == ["ChatGPT", "Threads"]
    assert r.signals[0].text == "OpenAI · Productivity" and r.signals[0].region == "US"
    bad = collect("apple_charts", category="charts", params={"charts": ["apps-top-free"]})
    assert bad.status == "error" and "media/chart/type" in bad.error


# ==================================================================== crypto ==

def test_coingecko(router, collect, fixture_json):
    router.add(r"search/trending", json=fixture_json("coingecko_trending.json"))
    r = collect("crypto", category="finance", params={"provider": "coingecko", "include": ["coins", "nfts", "categories"]})
    assert r.status == "ok" and r.count == 4
    coin = r.signals[0]
    assert coin.title == "Portal" and "$PORTAL" in coin.text and coin.metrics["change_24h"] == 216.27
    assert r.signals[3].text == "crypto category"


def test_coinmarketcap(router, collect, env):
    env(CMC_API_KEY="k")
    router.add(r"pro-api\.coinmarketcap\.com", json={"data": [
        {"id": 1, "name": "Foo", "symbol": "foo", "slug": "foo",
         "quote": {"USD": {"percent_change_24h": 55.5, "volume_24h": 2e7}}}]})
    r = collect("crypto", category="finance", auth_env=["CMC_API_KEY"], params={"provider": "coinmarketcap"})
    assert r.signals[0].title == "Foo" and r.signals[0].metrics["change_24h"] == 55.5
    assert router.calls[0].headers["X-CMC_PRO_API_KEY"] == "k"


# ===================================================================== SEC ==

def test_sec_edgar(router, collect, fixture_json):
    router.add(r"efts\.sec\.gov", json=fixture_json("sec_search.json"))
    r = collect("sec_edgar", category="finance", params={"terms_from": "", "terms": ["artificial intelligence"]})
    assert r.status == "ok" and r.count == 1                       # 2 documents of one filing = 1 signal
    s = r.signals[0]
    assert s.title == "artificial intelligence" and s.text.startswith("Artificial Intelligence Technology Solutions Inc. filed 8-K")
    assert s.url == "https://www.sec.gov/Archives/edgar/data/1498148/000149315226053603/ex99-1.htm"
    assert s.metrics["filings_total"] == 79
    q = router.calls[0].url.params
    assert q["q"] == '"artificial intelligence"' and "8-K" in q["forms"]


# ================================================================ academic ==

def test_arxiv(router, collect, fixture_text):
    router.add(r"export\.arxiv\.org", text=fixture_text("arxiv_feed.xml"))
    r = collect("academic", category="academic", params={"provider": "arxiv", "categories": ["cs.AI", "cs.LG"]})
    assert r.status == "ok" and r.count == 2
    s = r.signals[0]
    assert s.url.startswith("https://arxiv.org/abs/") and "v1" not in s.url and len(s.text) > 100
    assert router.calls[0].url.params["search_query"] == "cat:cs.AI OR cat:cs.LG"


def test_openalex_pubmed_biorxiv(router, collect, fixture_json, env):
    env(CONTACT_EMAIL="me@example.com")
    router.add(r"api\.openalex\.org/works", json=fixture_json("openalex_works.json"))
    router.add(r"esearch\.fcgi", json=fixture_json("pubmed_search.json"))
    router.add(r"esummary\.fcgi", json=fixture_json("pubmed_summary.json"))
    router.add(r"api\.biorxiv\.org", json=fixture_json("biorxiv_details.json"))
    oa = collect("academic", category="academic", params={"provider": "openalex"})
    assert oa.count == 1 and "Large models help models" in oa.signals[0].text
    assert router.calls[-1].url.params["mailto"] == "me@example.com"
    pm = collect("academic", category="academic", params={"provider": "pubmed"})
    assert pm.count == 2 and pm.signals[0].url == "https://pubmed.ncbi.nlm.nih.gov/43061281/"
    bx = collect("academic", category="academic", params={"provider": "biorxiv"})
    assert bx.count == 2 and bx.signals[0].url.startswith("https://www.biorxiv.org/content/10.")
    bad = collect("academic", category="academic", params={"provider": "nope"})
    assert bad.status == "error"


# ============================================================== government ==

def test_federal_register(router, collect):
    router.add(r"federalregister\.gov", json={"results": [
        {"title": "Airworthiness Directives; Boeing Airplanes", "abstract": "We are adopting a new rule.",
         "document_number": "2026-12345", "html_url": "https://www.federalregister.gov/d/2026-12345",
         "publication_date": "2026-11-27", "type": "Rule", "agencies": [{"name": "Federal Aviation Administration"}]}]})
    r = collect("gov", category="government", params={"provider": "federal_register", "types": ["RULE"]})
    s = r.signals[0]
    assert s.title.startswith("Airworthiness") and "Federal Aviation Administration" in s.text and s.region == "US"
    assert ("conditions[type][]", "RULE") in router.calls[0].url.params.multi_items()


def test_openfda(router, collect, fixture_json):
    router.add(r"api\.fda\.gov/food", json=fixture_json("openfda_food.json"))
    router.add(r"api\.fda\.gov/drug", status=404)                  # openFDA: no matches
    r = collect("gov", category="government", params={"provider": "openfda", "products": ["food", "drug"]})
    assert r.status == "ok" and r.count == 2
    assert r.signals[0].title.startswith("Food recall: ") and r.signals[0].metrics["class"] == 2


def test_congress(router, collect, env):
    env(DATA_GOV_API_KEY="k")
    router.add(r"api\.congress\.gov", json={"bills": [{"congress": 119, "type": "HR", "number": "42",
                                                       "title": "Heat Pump Rebate Act",
                                                       "latestAction": {"actionDate": "2026-11-20", "text": "Referred"}}]})
    r = collect("gov", category="government", auth_env=["DATA_GOV_API_KEY"], params={"provider": "congress"})
    assert r.signals[0].url == "https://www.congress.gov/bill/119th-congress/house-bill/42"


# ==================================================================== twitch ==

def test_twitch(router, collect, env):
    env(TWITCH_CLIENT_ID="id", TWITCH_CLIENT_SECRET="secret")
    router.add(r"id\.twitch\.tv/oauth2/token", method="POST", json={"access_token": "tok", "expires_in": 5000})
    router.add(r"helix/games/top", json={"data": [{"id": "1", "name": "Just Chatting"}, {"id": "2", "name": "Fortnite"}]})
    pages = iter([
        {"data": [{"game_id": "1", "viewer_count": 100}, {"game_id": "2", "viewer_count": 50}], "pagination": {"cursor": "c"}},
        {"data": [{"game_id": "1", "viewer_count": 25}], "pagination": {}},
    ])
    router.add(r"helix/streams", handler=lambda req: httpx.Response(200, json=next(pages)))
    kw = dict(category="social", auth_env=["TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"], params={"streams_pages": 5})
    r = collect("twitch", **kw)
    assert r.status == "ok" and _ids(r) == ["Just Chatting", "Fortnite"]
    assert r.signals[0].metrics["viewers"] == 125 and r.signals[0].metrics["streams"] == 2
    assert router.calls[1].headers["Authorization"] == "Bearer tok"
    router.calls.clear()
    pages = iter([{"data": [], "pagination": {}}])
    collect("twitch", **kw)
    assert router.count("oauth2/token") == 0                       # token cached


# ================================================================== telegram ==

def test_telegram_reads_only_new_posts(router, settings, make_cfg, env):
    from trending_agent.collectors.telegram import TelegramCollector
    env(TELEGRAM_API_ID="1", TELEGRAM_API_HASH="h")
    cfg = make_cfg("telegram", category="social", auth_env=["TELEGRAM_API_ID", "TELEGRAM_API_HASH"],
                   params={"channels": ["@newschan"]})
    calls = []

    def fake(self, channel, min_id, limit):
        calls.append((channel, min_id))
        return [m for m in ({"id": 7, "text": "Breaking: solid-state battery plant opens in Ohio", "views": 900},
                            {"id": 8, "text": "short"}) if m["id"] > min_id]
    TelegramCollector.read_channel = fake
    c = TelegramCollector(cfg, settings=settings, client=router.client)
    r = c.run()
    assert r.count == 1 and r.signals[0].url == "https://t.me/newschan/7" and r.signals[0].metrics["views"] == 900
    c.run()
    assert calls == [("newschan", 0), ("newschan", 8)]


# ======================================================================= CSV ==

def test_csv_netflix(router, collect, fixture_text):
    router.add(r"top10/data/all-weeks-global\.tsv", text=fixture_text("netflix_top10.tsv"))
    r = collect("csv", category="charts", url="https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv",
                params={"latest_by": "week", "where": {"category": "Films (English)"}, "mapping": {
                    "native_id": "{week}:{category}:{show_title}", "title": "show_title",
                    "text": "{category} · {season_title}", "published_at": "week",
                    "metrics.views": "weekly_views", "metrics.rank": "weekly_rank"}})
    assert r.status == "ok" and r.count == 10
    s = r.signals[0]
    assert s.title == "Guarding Stars" and s.text == "Films (English)" and s.metrics == {"views": 27600000, "rank": 1}
    assert s.published_at.date().isoformat() == "2026-11-22"


def test_csv_gzip_and_comma(router, collect):
    import gzip
    body = gzip.compress(b"name,count\nheat pump,\"1,200\"\n,5\n")
    router.add(r"data\.csv\.gz", content=body)
    r = collect("csv", category="jobs_economy", url="https://x.example/data.csv.gz",
                params={"mapping": {"title": "name", "metrics.count": "count"}, "id_per": "day"})
    assert r.count == 1 and r.signals[0].metrics["count"] == 1200


# ==================================================================== scrape ==

HTML = """<html><body>
<article class="row"><h2><a href="/a/one">Project One</a></h2><p>Fast  thing</p><span class="s">1.2k stars</span></article>
<article class="row"><h2><a href="https://x.example/two">Project Two</a></h2><span class="s">87</span></article>
<article class="row"><h2></h2></article></body></html>"""


def test_scrape_respects_robots(router, collect):
    pytest.importorskip("bs4")
    router.add(r"robots\.txt", text="User-agent: *\nDisallow: /private\n")
    router.add(r"/trending", text=HTML)
    kw = dict(category="developer", params={"item": "article.row", "title": "h2 a", "link": "h2 a@href", "text": "p",
                                            "metrics": {"stars": "span.s"}})
    r = collect("scrape", url="https://x.example/trending", **kw)
    assert r.status == "ok" and _ids(r) == ["Project One", "Project Two"]
    assert r.signals[0].url == "https://x.example/a/one" and r.signals[0].text == "Fast thing"
    assert r.signals[0].metrics["stars"] == 1200 and r.signals[1].metrics["stars"] == 87
    blocked = collect("scrape", url="https://x.example/private/page", **kw)
    assert blocked.status == "error" and "robots.txt disallows" in blocked.error
    assert router.count("/private/page") == 0                        # never fetched
