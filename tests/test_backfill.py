"""
tests/test_backfill.py

History loading: Wikipedia and Hacker News by day, GDELT sampling + scaling, re-runs, failures.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from trending_agent.core.backfill import run_backfill, runs_per_day
from trending_agent.storage.db import Database


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


def _wiki(make_cfg, **kw):
    return make_cfg("wikipedia", id="wikipedia_top", category="search", title_is_term=True, dedupe="id",
                    params={"projects": ["en.wikipedia"], "top_n": 10, "backfill_delay": 0}, **kw)


def _go(router, settings, db, sources, days=3, **kw):
    return run_backfill(days=days, sources=sources, settings=settings, db=db, client=router.client,
                        show_progress=False, **kw)


def test_runs_per_day():
    assert runs_per_day("every 15m") == 96 and runs_per_day("every 1h") == 24
    assert runs_per_day("every 30m") == 48 and runs_per_day("daily 06:30") == 1
    assert runs_per_day(None) == 96 and runs_per_day("weird") == 96


def test_wikipedia_backfill_keeps_the_same_article_on_every_day(router, settings, make_cfg, fixture_json, db):
    router.add(r"pageviews/top/en\.wikipedia", json=fixture_json("wikipedia_top.json"))
    s = _go(router, settings, db, [_wiki(make_cfg)])
    assert s.sources[0].status == "ok" and s.sources[0].new == 9        # 3 real articles x 3 days
    assert router.count(r"pageviews/top") == 3
    days = db.scalar("SELECT count(DISTINCT bucket_start) FROM term_obs "
                     "WHERE bucket_size = '1d' AND term_id = 'thanksgiving'")
    assert days == 3
    assert db.scalar("SELECT min(published_at) FROM signals") < db.scalar("SELECT max(published_at) FROM signals")
    # the signal counts in its own day, not today
    assert db.scalar("SELECT count(*) FROM signals WHERE fetched_at <> published_at") == 0


def test_without_id_dedupe_repeat_articles_would_be_dropped(router, settings, make_cfg, fixture_json, db):
    """Why wikipedia_top has `dedupe: id`: the URL is the same every day."""
    router.add(r"pageviews/top/en\.wikipedia", json=fixture_json("wikipedia_top.json"))
    cfg = make_cfg("wikipedia", id="wikipedia_top", category="search", title_is_term=True,
                   params={"projects": ["en.wikipedia"], "top_n": 10})
    assert _go(router, settings, db, [cfg]).sources[0].new == 3


def test_backfill_twice_does_not_double_counts(router, settings, make_cfg, fixture_json, db):
    router.add(r"pageviews/top/en\.wikipedia", json=fixture_json("wikipedia_top.json"))
    _go(router, settings, db, [_wiki(make_cfg)])
    before = db.scalar("SELECT sum(count) FROM term_obs")
    again = _go(router, settings, db, [_wiki(make_cfg)])
    assert again.sources[0].new == 0 and db.scalar("SELECT sum(count) FROM term_obs") == before


def test_wikipedia_missing_days_are_fine(router, settings, make_cfg, fixture_json, db):
    router.add(r"pageviews/top", status=404)
    s = _go(router, settings, db, [_wiki(make_cfg)])
    assert s.sources[0].status == "ok" and s.sources[0].new == 0 and s.failures == 0


def test_hackernews_backfill_by_day(router, settings, make_cfg, db):
    def handler(req: httpx.Request) -> httpx.Response:
        a = int(re.search(r"created_at_i>=(\d+)", req.url.params["numericFilters"]).group(1))
        return httpx.Response(200, json={"hits": [
            {"objectID": str(a), "title": f"Rust database story {a}", "url": f"https://x.example/{a}",
             "points": 120, "num_comments": 7, "created_at_i": a + 7200},
            {"objectID": f"{a}b", "title": None, "created_at_i": a + 10},           # no title: skipped
        ]})
    router.add(r"hn\.algolia\.com", handler=handler)
    cfg = make_cfg("hackernews", id="hackernews_top", category="social")
    s = _go(router, settings, db, [cfg], days=4)
    assert s.sources[0].new == 4 and router.count("hn.algolia.com") == 4
    assert db.scalar("SELECT count(DISTINCT bucket_start) FROM term_obs WHERE bucket_size = '1d' "
                     "AND term_id = 'rust'") == 4
    row = db.query("SELECT metrics, source FROM signals LIMIT 1")[0]
    assert row["source"] == "hackernews_top" and "120" in str(row["metrics"])
    assert _go(router, settings, db, [cfg], days=4).sources[0].new == 0


def test_gives_up_after_repeated_failures(router, settings, make_cfg, db):
    router.add(r"hn\.algolia\.com", status=500)
    cfg = make_cfg("hackernews", id="hackernews_top", category="social")
    s = _go(router, settings, db, [cfg], days=10)
    assert s.sources[0].status == "error" and "500" in s.sources[0].error
    assert s.failures == 5 and router.count("hn.algolia.com") == 5


def test_one_bad_day_does_not_stop_the_rest(router, settings, make_cfg, db):
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        a = int(re.search(r"created_at_i>=(\d+)", req.url.params["numericFilters"]).group(1))
        if calls["n"] == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"hits": [{"objectID": str(a), "title": "Quantum computing news",
                                                   "created_at_i": a + 60, "points": 1}]})
    router.add(r"hn\.algolia\.com", handler=handler)
    s = _go(router, settings, db, [make_cfg("hackernews", id="hackernews_top", category="social")], days=4)
    assert s.sources[0].status == "ok" and s.sources[0].new == 3 and s.failures == 1


def test_gdelt_is_opt_in_and_scaled(router, settings, make_cfg, fixture_text, db):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.gkg.csv", fixture_text("gdelt_gkg_sample.tsv"))
    router.add(r"gkg\.csv\.zip", content=buf.getvalue())
    cfg = make_cfg("gdelt", id="gdelt_gkg", category="news", schedule="every 15m", params={"mode": "gkg"})

    off = _go(router, settings, db, [cfg], days=2)
    assert off.sources == [] and "--gdelt" in off.skipped[0] and router.count("gkg") == 0

    on = _go(router, settings, db, [cfg], days=2, gdelt=True, gdelt_per_day=2)
    assert router.count("gkg") == 4 and on.sources[0].new > 0
    counts = [r["count"] for r in db.query("SELECT count FROM term_obs WHERE bucket_size = '1d'")]
    assert counts and all(c % 48 == 0 for c in counts)          # 96 live runs/day / 2 sampled files = x48


def test_gdelt_missing_file_is_skipped(router, settings, make_cfg, db):
    router.add(r"gkg\.csv\.zip", status=404)
    cfg = make_cfg("gdelt", id="gdelt_gkg", category="news", schedule="every 15m", params={"mode": "gkg"})
    s = _go(router, settings, db, [cfg], days=1, gdelt=True, gdelt_per_day=3)
    assert s.sources[0].status == "ok" and s.sources[0].new == 0 and s.failures == 0


def test_unsupported_and_keyless_sources_are_reported(router, settings, make_cfg, db):
    rss = make_cfg("rss", id="news_rss", category="news", url="https://x.example/rss")
    gh = make_cfg("github", id="github_new_repos", category="developer", auth_env=["NO_SUCH_KEY_XYZ"])
    s = _go(router, settings, db, [rss, gh], days=1)
    assert s.sources == [] and any("needs NO_SUCH_KEY_XYZ" in x for x in s.skipped) is False   # github unsupported
    s = _go(router, settings, db, [rss], days=1)
    assert s.sources == []


def test_backfilled_history_gives_detection_a_baseline(router, settings, make_cfg, fixture_json, db):
    """End to end: 30 days of backfilled Wikipedia + Hacker News, then a live spike is judged against it.
    A live-only source with no history yet does not take part until it has some."""
    from trending_agent.core.models import Signal, TermObservation
    from trending_agent.detection.engine import detect
    from trending_agent.detection.timeseries import floor

    router.add(r"pageviews/top/en\.wikipedia", json=fixture_json("wikipedia_top.json"))
    router.add(r"hn\.algolia\.com", handler=lambda req: httpx.Response(200, json={"hits": [{
        "objectID": re.search(r"created_at_i>=(\d+)", req.url.params["numericFilters"]).group(1),
        "title": "Thanksgiving", "created_at_i": int(re.search(r"created_at_i>=(\d+)", req.url.params["numericFilters"])
                                                     .group(1)) + 600, "points": 3}]}))
    _go(router, settings, db, [_wiki(make_cfg), make_cfg("hackernews", id="hackernews_top", category="social")],
        days=30)
    assert db.scalar("SELECT count(*) FROM term_obs WHERE term_id = 'thanksgiving' AND source = 'hackernews_top' "
                     "AND bucket_size = '1d'") == 30

    now = datetime.now(UTC).replace(hour=20, minute=0, second=0, microsecond=0)
    today = floor(now, "1d")
    db.insert_signals([Signal.build("news_a", "news", native_id="a", fetched_at=now, title="x")])
    for src in ("wikipedia_top", "hackernews_top", "news_a"):
        for size, off in (("1d", timedelta()), ("1h", timedelta(hours=1))):
            db.upsert_term_obs([TermObservation(term_id="thanksgiving", source=src, bucket_start=today + off,
                                                count=12, weighted_count=12)], size)
    r = detect(db, settings, as_of=now)
    t = {x.trend_id: x for x in r.trends}["thanksgiving"]
    assert sorted(t.categories) == ["search", "social"]          # news_a has no history yet: not counted
    assert "news_a" not in t.sources and t.max_z > 3
