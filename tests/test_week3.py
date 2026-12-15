"""
tests/test_week3.py

Google Trends, YouTube, Bluesky (stream sample + trends), the scheduler, and the daily report.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from trending_agent.core.models import Signal, TermObservation
from trending_agent.storage.db import Database

NOW = datetime(2026, 6, 15, 18, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


# ============================================================ google trends ==

def test_parse_traffic():
    from trending_agent.collectors.google_trends import parse_traffic
    assert parse_traffic("2000+") == 2000 and parse_traffic("50K+") == 50_000
    assert parse_traffic("1M+") == 1_000_000 and parse_traffic("1,500+") == 1500
    assert parse_traffic("") == 0 and parse_traffic(None) == 0


def test_google_trends(router, collect, fixture_text):
    router.add(r"trending/rss\?geo=US", text=fixture_text("google_trends_rss.xml"))
    router.add(r"trending/rss\?geo=GB", text=fixture_text("google_trends_rss.xml"))
    r = collect("google_trends", category="search", params={"geos": ["US", "GB"], "max_news": 2})
    assert r.status == "ok" and r.count == 6
    us = [s for s in r.signals if s.region == "US"]
    assert [s.title for s in us] == ["sec championship game", "cruise ship outbreak", "millonarios - américa"]
    assert [s.metrics["views"] for s in us] == [5000, 500, 50_000]
    assert us[0].url.startswith("https://247sports.com/") and us[0].text.count("\n") == 1      # 2 headlines
    assert us[0].lang == "en" and us[0].published_at is not None
    assert len({s.id for s in r.signals}) == 6                 # same query in 2 regions = 2 signals


def test_google_trends_without_news_links_uses_explore_url(router, collect):
    xml = ('<rss xmlns:ht="https://trends.google.com/trending/rss"><channel><item><title>heat pump rebate</title>'
           '<ht:approx_traffic>200+</ht:approx_traffic></item><item><title></title></item></channel></rss>')
    router.add(r"trending/rss", text=xml)
    r = collect("google_trends", category="search", params={"geos": ["CA"]})
    assert r.count == 1 and r.signals[0].url == "https://trends.google.com/trends/explore?q=heat+pump+rebate&geo=CA"


# ================================================================== youtube ==

def test_youtube(router, collect, fixture_json, env):
    env(YOUTUBE_API_KEY="yt_test")
    router.add(r"youtube/v3/videos", json=fixture_json("youtube_popular.json"))
    r = collect("youtube", category="social", auth_env=["YOUTUBE_API_KEY"], params={"regions": ["US"], "max_results": 3})
    assert r.status == "ok" and r.count == 2                   # item without a title is skipped
    v = r.signals[0]
    assert v.url == "https://www.youtube.com/watch?v=abc123XYZ00" and v.lang == "en" and v.region == "US"
    assert v.metrics == {"views": 1834021, "likes": 90211, "comments": 4410, "rank": 1}
    assert "Tags: solid-state battery" in v.text and "Chapters" in v.text and "0:00" not in v.text
    q = router.calls[0].url.params
    assert q["chart"] == "mostPopular" and q["regionCode"] == "US" and q["key"] == "yt_test" and q["maxResults"] == "3"


def test_youtube_needs_key(collect, monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    r = collect("youtube", category="social", auth_env=["YOUTUBE_API_KEY"])
    assert r.status == "skipped"


# ================================================================== bluesky ==

def _post(did, rkey, text, langs=("en",), tags=(), reply=False, kind="commit", op="create"):
    rec = {"text": text, "langs": list(langs), "createdAt": "2026-06-15T17:59:00Z"}
    if tags:
        rec["facets"] = [{"features": [{"$type": "app.bsky.richtext.facet#tag", "tag": t}]} for t in tags]
    if reply:
        rec["reply"] = {"root": {}, "parent": {}}
    return {"did": did, "kind": kind, "commit": {"operation": op, "collection": "app.bsky.feed.post",
                                                 "rkey": rkey, "record": rec}}


def test_bluesky_firehose_sample(router, settings, make_cfg):
    from trending_agent.collectors.bluesky_firehose import BlueskyFirehoseCollector
    msgs = [
        _post("did:a", "1", "Solid-state batteries are finally shipping in phones", tags=["batteries"]),
        _post("did:a", "2", "Second post from the same account about batteries"),
        _post("did:a", "3", "Third post from the same account gets dropped"),
        _post("did:b", "1", "Uma notícia sobre baterias de estado sólido", langs=("pt",)),
        _post("did:c", "1", "This is a reply about solid-state batteries", reply=True),
        _post("did:d", "1", "short"),
        _post("did:e", "1", "Jersey sale #a #b #c #d #e #f #g cheap jerseys", tags=list("abcdefg")),
        _post("did:f", "1", "Deleting this post about something else", op="delete"),
        {"kind": "identity", "did": "did:g"},
        _post("did:h", "1", "Heat pumps are everywhere this winter", langs=("en-US",)),
    ]
    cfg = make_cfg("bluesky_firehose", params={"sample_seconds": 1, "langs": ["en"], "max_per_author": 2})
    c = BlueskyFirehoseCollector(cfg, settings=settings, client=router.client)
    c.messages = lambda seconds: iter(msgs)
    r = c.run()
    assert r.status == "ok"
    texts = [s.text for s in r.signals]
    assert len(texts) == 3 and texts[0].endswith("#batteries") and "Heat pumps" in texts[2]
    assert all(s.url == "" and "did:" not in s.id + s.text for s in r.signals)     # no author ids stored
    assert r.signals[2].lang == "en"


def test_bluesky_firehose_max_posts(router, settings, make_cfg):
    from trending_agent.collectors.bluesky_firehose import BlueskyFirehoseCollector
    cfg = make_cfg("bluesky_firehose", params={"max_posts": 5, "max_per_author": 99})
    c = BlueskyFirehoseCollector(cfg, settings=settings, client=router.client)
    c.messages = lambda seconds: iter(_post("did:x", str(i), f"Post number {i} about quantum computing")
                                      for i in range(100))
    assert c.run().count == 5


def test_bluesky_trends(router, collect, fixture_json):
    router.add(r"getTrends", json=fixture_json("bluesky_trends.json"))
    r = collect("bluesky_trends", category="social")
    assert r.status == "ok" and r.count == 3
    s = r.signals[0]
    assert s.title == "Gates Foundation funds AI school tools" and s.metrics["posts"] == 147
    assert s.url.startswith("https://bsky.app/profile/") and s.text


# ================================================================ scheduler ==

def test_parse_schedule():
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    from trending_agent.core.scheduler import ScheduleError, is_interval, parse_schedule
    t = parse_schedule("every 15m")
    assert isinstance(t, IntervalTrigger) and t.interval == timedelta(minutes=15)
    assert parse_schedule("every 2h").interval == timedelta(hours=2)
    assert parse_schedule("Every 1 day").interval == timedelta(days=1)
    d = parse_schedule("daily 06:30", "America/New_York")
    assert isinstance(d, CronTrigger) and str(d.timezone) == "America/New_York"
    nxt = d.get_next_fire_time(None, datetime(2026, 6, 15, 12, 0, tzinfo=UTC))
    assert (nxt.hour, nxt.minute, nxt.day) == (6, 30, 16)
    assert isinstance(parse_schedule("cron 0 */2 * * *"), CronTrigger)
    assert is_interval("every 30m") and not is_interval("daily 07:00")
    for bad in ("", "sometimes", "every 0m", "every 10s", "daily 25:00", "cron nonsense"):
        with pytest.raises(ScheduleError):
            parse_schedule(bad)


def test_build_scheduler_plan(settings, make_cfg, monkeypatch):
    from trending_agent.core.scheduler import build_scheduler
    monkeypatch.delenv("NO_SUCH_KEY_ABC", raising=False)
    settings.run = {"detect": "every 1h", "report": "daily 07:00", "stagger_seconds": 10, "run_on_start": True}
    srcs = [
        make_cfg("hackernews", id="hn", schedule="every 15m"),
        make_cfg("rss", id="rss", category="news", schedule="every 30m"),
        make_cfg("wikipedia", id="wiki", category="search", schedule="daily 06:30"),
        make_cfg("wikipedia", id="wiki_fresh", category="search", schedule="daily 06:30"),
        make_cfg("github", id="gh", category="developer", auth_env=["NO_SUCH_KEY_ABC"]),
        make_cfg("rss", id="off", category="news", enabled=False),
        make_cfg("rss", id="bad", category="news", schedule="whenever"),
    ]
    last_ok = {"wiki_fresh": NOW - timedelta(hours=3)}           # 'wiki' never ran -> runs at start
    sched, plan = build_scheduler(settings, sources=srcs, now=NOW, last_ok=last_ok)
    by = {p.id: p for p in plan}
    assert "off" not in by
    assert by["gh"].note.startswith("skipped: needs NO_SUCH_KEY_ABC") and by["gh"].next_run is None
    assert "unknown schedule" in by["bad"].note
    starts = sorted((by[i].next_run, i) for i in ("hn", "rss", "wiki"))
    assert [i for _, i in starts] == ["hn", "rss", "wiki"] and starts[0][0] == NOW
    assert starts[1][0] - starts[0][0] == timedelta(seconds=10)  # staggered
    assert by["wiki_fresh"].next_run > NOW + timedelta(hours=1)   # ran recently: waits for 06:30
    assert by["detect"].next_run < NOW + timedelta(minutes=1)
    assert by["report"].next_run.astimezone(UTC) > NOW
    assert {j.id for j in sched.get_jobs()} == {"collect:hn", "collect:rss", "collect:wiki", "collect:wiki_fresh",
                                               "detect", "report", "content", "content_metrics", "retention",
                                               "backup"}


def test_build_scheduler_no_initial_run(settings, make_cfg):
    from trending_agent.core.scheduler import build_scheduler
    srcs = [make_cfg("hackernews", id="hn", schedule="every 15m")]
    _, plan = build_scheduler(settings, sources=srcs, now=NOW, run_on_start=False, last_ok={})
    assert plan[0].next_run - NOW >= timedelta(minutes=14)


def test_scheduler_runs_jobs(settings, make_cfg):
    """Start for real with fake jobs; every interval job fires once right away."""
    import threading

    from apscheduler.schedulers.background import BackgroundScheduler

    from trending_agent.core.scheduler import build_scheduler
    ran, done = [], threading.Event()

    def collect(cfg):
        ran.append(cfg.id)

    def detect():
        ran.append("detect")
        done.set()

    settings.run = {"detect": "every 1h", "report": "", "retention": "", "backup": "", "stagger_seconds": 0.05, "run_on_start": True}
    srcs = [make_cfg("hackernews", id="a", schedule="every 1h"), make_cfg("hackernews", id="b", schedule="every 1h")]
    sched, _ = build_scheduler(settings, sources=srcs, jobs={"collect": collect, "detect": detect})
    bg = BackgroundScheduler(timezone=sched.timezone)
    bg._executors, bg._job_defaults = {}, sched._job_defaults
    bg.add_executor(sched._executors["default"])
    for job in sched.get_jobs():
        bg.add_job(job.func, job.trigger, args=job.args, id=job.id, next_run_time=datetime.now(UTC))
    bg.start()
    try:
        assert done.wait(10)
    finally:
        bg.shutdown(wait=False)
    assert sorted(ran) == ["a", "b", "detect"]


# =================================================================== report ==

def _seed_report_db(db):
    from trending_agent.core.models import make_id
    ids = {"news_a": make_id("news_a", "n1"), "soc_a": make_id("soc_a", "s1")}
    db.insert_signals([
        Signal.build("news_a", "news", native_id="n1", url="https://www.example.com/story", fetched_at=NOW,
                     title="Solid-state batteries", published_at=NOW - timedelta(hours=2)),
        Signal.build("soc_a", "social", native_id="s1", url="https://forum.example.org/t/1", fetched_at=NOW,
                     title="batteries thread", published_at=NOW - timedelta(hours=1), region="US"),
    ])
    today = NOW.replace(hour=0)
    for src, base, spike in (("news_a", 6, 36), ("soc_a", 3, 24)):
        obs1d = [TermObservation(term_id="solid state battery", source=src, bucket_start=today - timedelta(days=d),
                                 count=base, weighted_count=base) for d in range(1, 30)]
        obs1d.append(TermObservation(term_id="solid state battery", source=src, bucket_start=today, count=spike,
                                     weighted_count=spike, sample_signal_ids=[ids[src]]))
        db.upsert_term_obs(obs1d, "1d")
        db.upsert_term_obs([o.model_copy(update={"bucket_start": o.bucket_start + timedelta(hours=1)})
                            for o in obs1d], "1h")
    db.upsert_terms([("solid state battery", "Solid-state battery", "entity")], seen_at=NOW)
    # watchlist term with history in a mature source
    db.upsert_term_obs([TermObservation(term_id="nvidia", source="news_a", bucket_start=today - timedelta(days=d),
                                        count=4 if d else 30, weighted_count=4) for d in range(30)], "1d")


def test_report_renders_every_section(db, settings):
    from trending_agent.detection.engine import detect
    from trending_agent.output.report_md import ReportData, render, sparkline, watchlist_movers
    _seed_report_db(db)
    res = detect(db, settings, as_of=NOW)
    d = ReportData(day=NOW.date(), as_of=NOW, tz="America/New_York", trends=res.trends, new_today=res.trends,
                   history_days=30, stats={"signals_24h": 1234, "sources_24h": 5})
    d.sparks = {t.trend_id: sparkline([6, 6, 6, 6, 6, 9, 60]) for t in res.trends}
    d.deltas = {t.trend_id: None for t in res.trends}
    d.movers = watchlist_movers(db, NOW)
    d.health = [{"source": "news_a", "last_status": "error", "last_error": "HTTP 503", "new_signals": 0},
                {"source": "soc_a", "last_status": "ok", "last_error": None, "new_signals": 0}]
    text = render(d)
    assert "# Trend report — Monday, June 15, 2026" in text and "1,234 signals from 5 sources" in text
    assert "## Top trends (1)" in text and "Warming up" not in text
    assert "**Solid-state battery**" in text and "news, social" in text and "| new |" in text
    assert "[example.com](https://www.example.com/story)" in text and "[forum.example.org]" in text
    assert "## New today" in text and "## Review" in text and "| 1 | Solid-state battery |" in text
    nv = next(m for m in d.movers if m.label == "Nvidia")
    assert nv.z and nv.z > 4 and "Nvidia 🔔" in text
    assert "❌ **news_a** error: HTTP 503" in text and "⚠️ **soc_a**" in text


def test_report_empty_and_warming_up(db, settings):
    from trending_agent.output.report_md import ReportData, render, sparkline
    d = ReportData(day=NOW.date(), as_of=NOW, tz="America/New_York", warming_up=10, scanned=10, history_days=2)
    text = render(d)
    assert "Warming up" in text and "No trends passed" in text and "## Review" not in text
    assert "No watchlist terms" in text
    assert sparkline([0, 0]) == "▁▁" and sparkline([0, 8]) == "▁█" and sparkline([]) == ""


def test_watchlist_ignores_sources_without_history(db):
    from trending_agent.output.report_md import watchlist_movers
    today = NOW.replace(hour=0)
    db.upsert_term_obs([TermObservation(term_id="nvidia", source="new_feed", bucket_start=today - timedelta(days=d),
                                        count=20, weighted_count=20) for d in range(2)], "1d")
    m = next(x for x in watchlist_movers(db, NOW) if x.label == "Nvidia")
    assert m.z is None and m.today == 20 and m.week_change is None


def test_write_report_file(db, settings):
    from trending_agent.output.report_md import write_report
    _seed_report_db(db)
    path = write_report(db, settings=settings)
    assert path.exists() and path.name.endswith(".md") and path.read_text(encoding="utf-8").startswith("# Trend report")


def test_past_report_does_not_save(db, settings):
    from datetime import date

    from trending_agent.output.report_md import build_report
    _seed_report_db(db)
    build_report(db, day=date(2026, 6, 15), settings=settings)
    assert db.scalar("SELECT count(*) FROM trends") == 0


# ================================================================ database ==

def test_database_locked_message(tmp_path):
    import duckdb

    from trending_agent.storage import db as dbmod
    real = duckdb.connect

    def locked(*a, **k):
        raise duckdb.IOException('IO Error: Could not set lock on file "x.duckdb": Conflicting lock is held')
    try:
        duckdb.connect = locked
        with pytest.raises(dbmod.DatabaseLocked, match="trend run"):
            dbmod.Database(tmp_path / "x.duckdb")
    finally:
        duckdb.connect = real
