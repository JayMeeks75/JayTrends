"""
tests/test_v2.py

v0.2: day-one detection, forecast + breakouts, analyst briefing, review log + decision gate,
dashboard API, and history loading for more sources. No network.
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from trending_agent.core.models import Signal, TermObservation, Trend
from trending_agent.detection.timeseries import floor
from trending_agent.scoring.score import Breakout, ColdStart, load_scoring
from trending_agent.storage.db import Database

AS_OF = datetime(2026, 6, 15, 15, 0, tzinfo=UTC)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
MATURE = {"wiki": "search", "hn": "social", "gd": "news"}
YOUNG = {"feed_a": "news", "feed_b": "news", "sky": "social"}


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


def _register(db, mapping):
    db.insert_signals([Signal.build(s, c, native_id=f"anchor-{s}", fetched_at=AS_OF - HOUR, title=s)
                       for s, c in mapping.items()])


def _obs(db, term, source, start, count, size):
    db.upsert_term_obs([TermObservation(term_id=term, source=source, bucket_start=start, count=count,
                                        weighted_count=count, sample_signal_ids=[f"anchor-{source}"])], size)


def seed_coldstart(db):
    """Three mature sources with 20 days of history, three sources that started this morning.

    'burst' is rare in history but heavy in the young sources; 'common' keeps its usual share."""
    _register(db, {**MATURE, **YOUNG})
    today = floor(AS_OF, "1d")
    for t, label in (("filler", "Filler"), ("burst", "Burst Topic"), ("common", "Common Word")):
        db.upsert_terms([(t, label, "keyword")], seen_at=AS_OF)
    for src in MATURE:
        for d in range(1, 21):
            day = today - DAY * d
            for term, n in (("filler", 1000), ("burst", 1 if src == "gd" else 0), ("common", 50)):
                if n:
                    _obs(db, term, src, day, n, "1d")
                    _obs(db, term, src, day + 2 * HOUR, n, "1h")
        _obs(db, "filler", src, today, 400, "1d")
        _obs(db, "filler", src, AS_OF - 2 * HOUR, 400, "1h")
    for src in YOUNG:
        for term, n in (("filler", 1000), ("burst", 30), ("common", 50)):
            _obs(db, term, src, today, n, "1d")
            _obs(db, term, src, AS_OF - 3 * HOUR, n, "1h")


# ================================================================ cold start ==

def test_coldstart_finds_burst_not_common_vocab(db):
    from trending_agent.detection.coldstart import anscombe_z, find_coldstart
    from trending_agent.detection.timeseries import source_categories, source_data_starts
    seed_coldstart(db)
    cfg = ColdStart(use_wordfreq=False, min_pool_mass=10_000)
    found = find_coldstart(db, AS_OF, cfg, source_categories(db), source_data_starts(db, "1d"), 7)
    ids = [c.term_id for c in found]
    assert ids == ["burst"]
    c = found[0]
    assert c.observed == 90 and c.lift > 20 and c.z > 6 and c.categories == ["news", "social"]
    assert c.borrowed_share > 0.9                       # young sources: almost all of E is borrowed
    assert anscombe_z(10, 10) == pytest.approx(0, abs=1e-9) and anscombe_z(40, 2) > 4


def test_coldstart_needs_two_categories(db):
    from trending_agent.detection.coldstart import find_coldstart
    from trending_agent.detection.timeseries import source_categories, source_data_starts
    seed_coldstart(db)
    db.execute("DELETE FROM term_obs WHERE term_id = 'burst' AND source = 'sky'")
    found = find_coldstart(db, AS_OF, ColdStart(use_wordfreq=False, min_pool_mass=10_000, min_sources=2),
                           source_categories(db), source_data_starts(db, "1d"), 7)
    assert found == []                                  # news only: one noisy category can't make a trend


def test_detect_marks_day_one_trends_provisional(db, settings):
    from trending_agent.detection.engine import detect
    seed_coldstart(db)
    cfg = load_scoring().model_copy(deep=True)
    cfg.detection.coldstart = ColdStart(use_wordfreq=False, min_pool_mass=10_000, enabled=False)
    assert "burst" not in {t.trend_id for t in detect(db, settings, cfg, as_of=AS_OF).trends}   # v0.1 behaviour
    cfg.detection.coldstart.enabled = True
    res = detect(db, settings, cfg, as_of=AS_OF)
    burst = next(t for t in res.trends if t.trend_id == "burst")
    assert res.coldstart >= 1 and burst.provisional and burst.detector == "coldstart"
    assert burst.signals["lift"] > 20 and burst.signals["expected_24h"] > 0
    assert burst.forecast["basis"] in ("momentum", "too early") and "outlook" in burst.forecast
    # saved with its meta, read back by top_trends
    db.upsert_trends(res.trends)
    row = next(r for r in db.top_trends(10) if r["trend_id"] == "burst")
    assert row["provisional"] is True and row["detector"] == "coldstart" and row["forecast"]["outlook"]
    # a second run re-finds it on the day-one baseline instead of a weak "tracked" re-score
    again = detect(db, settings, cfg, as_of=AS_OF)
    assert next(t for t in again.trends if t.trend_id == "burst").detector == "coldstart"


def test_why_explains_day_one(db):
    from trending_agent.intelligence.explain import why
    t = Trend(trend_id="x", label="X", first_seen=AS_OF, provisional=True, max_z=7.1,
              signals={"observed_24h": 90, "expected_24h": 1.2, "lift": 75}, categories=["news", "social"])
    assert "expected from comparable sources" in why(db, t, now=AS_OF) and "75x" in why(db, t, now=AS_OF)


# ================================================================== forecast ==

def test_holt_and_outlook():
    from trending_agent.detection.forecast import forecast_series, holt_damped, outlook
    up, err = holt_damped([2, 4, 8, 16, 32])
    assert up[0] > 32 and up[2] > up[0] and err < 1
    down, _ = holt_damped([40, 30, 20, 12, 6])
    assert down[2] < down[0] < 12
    assert outlook(0.3, 2.0, 0.5) == "accelerating" and outlook(0.2, 1.0, 0.3) == "growing"
    assert outlook(-0.3, 0.5, -0.4) == "cooling" and outlook(0.0, 1.0, 0.0) == "plateau"
    fc = forecast_series([0] * 10 + [3, 5, 9, 14, 6], 1.8, AS_OF, 3)
    assert fc["basis"] == "curve" and fc["growth_7d"] > 0 and len(fc["next_days"]) == 3
    early = forecast_series([0] * 14 + [5], None, AS_OF, 2, today_all=40)
    assert early["basis"] == "too early" and early["confidence"] < 0.4
    scaled = forecast_series([0] * 10 + [3, 5, 9, 14, 6], 1.0, AS_OF, 3, scale=10)
    assert scaled["next_days"][0] == pytest.approx(fc["next_days"][0] * 10, rel=0.01)


def seed_hourly(db):
    _register(db, {"a": "news", "b": "social", "c": "developer"})
    db.upsert_terms([("spiky", "Spiky", "keyword"), ("steady", "Steady", "keyword")], seen_at=AS_OF)
    for src in "abc":
        for h in range(48):
            start = floor(AS_OF, "1h") - HOUR * h
            _obs(db, "filler", src, start, 100, "1h")
            _obs(db, "steady", src, start, 4, "1h")
            _obs(db, "spiky", src, start, 20 if h < 3 else (1 if h % 6 == 0 else 0), "1h")


def test_breakouts_and_share_momentum(db):
    from trending_agent.detection.forecast import find_breakouts, share_momentum
    seed_hourly(db)
    out = find_breakouts(db, AS_OF, Breakout())
    assert [b.term_id for b in out] == ["spiky"]
    assert out[0].label == "Spiky" and out[0].ratio > 3 and out[0].categories == ["developer", "news", "social"]
    assert share_momentum(db, ["spiky"], AS_OF) > 5
    assert share_momentum(db, ["steady"], AS_OF) == pytest.approx(1.0, rel=0.15)
    assert find_breakouts(db, AS_OF, Breakout(), exclude={"spiky"}) == []


def test_breakouts_ignore_sources_that_just_started(db):
    from trending_agent.detection.forecast import find_breakouts
    _register(db, {"a": "news", "b": "social", "c": "developer"})
    for src in "abc":                                   # all data is from the last 3 hours
        for h in range(3):
            _obs(db, "spiky", src, floor(AS_OF, "1h") - HOUR * h, 20, "1h")
    assert find_breakouts(db, AS_OF, Breakout()) == []


# ================================================================== briefing ==

class FakeLLM:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    def available(self):
        return True

    def generate(self, prompt, system="", max_tokens=None, temperature=None, retries=1, json_mode=False):
        self.prompts.append((prompt, json_mode))
        return self.replies.pop(0)


def _trends():
    mk = lambda tid, score, prov=False: Trend(
        trend_id=tid, label=tid.title(), terms=[tid], first_seen=AS_OF - DAY, score=score, max_z=6,
        categories=["news", "social"], sources=["news_a", "soc_a"], lifecycle_stage="rising", provisional=prov,
        forecast={"outlook": "accelerating", "growth_7d": 0.5, "momentum": 2.0, "confidence": 0.4, "basis": "curve"},
        signals={"spread": ["developer", "news"]})
    return [mk("solid state battery", 80), mk("heat pump", 60, True)]


def test_briefing_fallback_and_cache(db):
    from trending_agent.intelligence.briefing import build_briefing, load_briefing
    b = build_briefing(db, _trends(), day=AS_OF.date(), llm=False, now=AS_OF)
    assert b.method == "fallback" and len(b.notes) == 2 and b.counts["fallback"] == 2
    n = b.notes[0]
    assert n.angle.startswith("Developer-led") and n.watch_next and n.confidence in ("low", "medium", "high")
    assert "day-one" in b.notes[1].risk.lower() and b.headline and b.summary and b.watch
    md = b.markdown()
    assert "# Analyst briefing" in md and "**Angle:**" in md and "(day-one baseline)" in md
    again = build_briefing(db, _trends(), day=AS_OF.date(), llm=False, now=AS_OF)
    assert again.counts["cached"] == 2
    stored = load_briefing(db, AS_OF.date())
    assert stored["headline"] == b.headline and len(stored["notes"]) == 2


def test_briefing_with_llm(db):
    from trending_agent.intelligence.briefing import build_briefing, parse_json
    note = {"what": "A battery type.", "why_now": "A carmaker announced it.", "drivers": "news outlets",
            "angle": "Write an explainer.", "watch_next": "Supplier deals.", "risk": "Hype.", "confidence": "HIGH"}
    overall = {"headline": "Batteries lead", "summary": "Two energy stories.", "watch": ["Heat Pump", "Nope"]}
    db.insert_signals([Signal.build("news_a", "news", native_id=f"n{i}", url=f"https://n.example/{i}", title=t,
                                    fetched_at=AS_OF - HOUR) for i, t in enumerate(
        ["Solid State Battery plant opens", "Heat Pump sales jump"])])
    llm = FakeLLM(["```json\n" + json.dumps(note) + "\n```", "Sure! " + json.dumps(note), json.dumps(overall)])
    b = build_briefing(db, _trends(), day=AS_OF.date(), llm=llm, now=AS_OF)
    assert b.method == "llm" and b.counts["llm"] == 2 and b.notes[0].confidence == "high"
    assert b.headline == "Batteries lead" and b.watch == ["Heat Pump"]
    assert all(js for _, js in llm.prompts) and "Spread (first seen in): developer → news" in llm.prompts[0][0]
    assert parse_json('noise {"a": 1} tail') == {"a": 1}
    with pytest.raises(ValueError):
        parse_json("no json here")


def test_briefing_llm_failure_falls_back(db):
    from trending_agent.intelligence.briefing import build_briefing
    b = build_briefing(db, _trends()[:1], day=AS_OF.date(), llm=FakeLLM(["not json", "still not"]), now=AS_OF)
    assert b.notes[0].method == "fallback" and b.headline


# ==================================================================== review ==

def test_review_gate_and_log(db, tmp_path):
    from trending_agent.output.review import START, decision_gate, save_review, sync_review_log
    seed_coldstart(db)
    db.upsert_trends([Trend(trend_id="burst", label="Burst Topic", first_seen=AS_OF - DAY, score=70)])
    db.execute("UPDATE trend_history SET as_of = ?", [AS_OF - 3 * DAY])
    day = AS_OF.date()
    save_review(db, day, "burst", "Burst Topic", rank=1, score=70, is_real="yes", seen_elsewhere="n")
    save_review(db, day, "common", "Common Word", rank=2, is_real="n", notes="generic | word")
    row = save_review(db, day, "burst", "Burst Topic", acted_on="y")      # partial update keeps the rest
    assert row["is_real"] == "y" and row["seen_elsewhere"] == "n" and row["acted_on"] == "y"
    with pytest.raises(ValueError):
        save_review(db, day, "burst", "Burst Topic", is_real="maybe")
    g = decision_gate(db, day)
    assert g.precision == 0.5 and g.leads == 1 and g.acted == 1 and g.passes["precision"] is False
    assert g.lead_days is not None and g.passes["acted"] is True and g.weeks[0]["days"] == 1

    log = tmp_path / "REVIEW_LOG.md"
    log.write_text("# Review Log\n\nMy own notes stay.\n", encoding="utf-8")
    sync_review_log(db, log, day)
    sync_review_log(db, log, day)                       # idempotent: one block, notes kept
    text = log.read_text(encoding="utf-8")
    assert text.count(START) == 1 and "My own notes stay." in text and "generic \\| word" in text
    assert "| 1 | Burst Topic | y | n | y |" in text and "Real: 1 / 2" in text


# ======================================================================= API ==

def test_dashboard_api(db, settings, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from trending_agent.intelligence.briefing import build_briefing
    from trending_agent.output.api import create_app
    seed_coldstart(db)
    trends = _trends()
    db.upsert_trends(trends)
    build_briefing(db, trends, day=date.today(), llm=False)
    monkeypatch.setattr("trending_agent.output.api.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.output.review.review_log_path", lambda: settings.paths.data_dir / "RL.md")
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8000")
    assert c.get("/", follow_redirects=False).headers["location"] == "/dashboard"
    page = c.get("/dashboard")
    assert page.status_code == 200 and "Uncle Jay Knows" in page.text and "/api/overview" in page.text
    o = c.get("/api/overview", params={"hours": 720}).json()
    assert {t["trend_id"] for t in o["trends"]} == {"solid state battery", "heat pump"}
    hp = next(t for t in o["trends"] if t["trend_id"] == "heat pump")
    assert hp["provisional"] is True and len(hp["spark"]) == 15 and o["briefing"]["notes"]
    d = c.get("/api/trend/heat pump").json()
    assert len(d["daily_30d"]) == 31 and len(d["hourly_48h"]) == 48 and d["note"]["trend_id"] == "heat pump"
    assert c.get("/api/trend/nope").status_code == 404
    r = c.post("/api/review", json={"trend_id": "heat pump", "label": "Heat Pump", "rank": 2, "is_real": "y"})
    assert r.status_code == 200 and r.json()["is_real"] == "y"
    assert c.post("/api/review", json={"trend_id": "x", "label": "X", "is_real": "?"}).status_code == 400
    assert [x["trend_id"] for x in c.get("/api/reviews").json()] == ["heat pump"]
    assert c.get("/api/gate").json()["reviewed"] == 1
    assert (settings.paths.data_dir / "RL.md").exists()
    assert c.get("/api/briefing").json()["headline"]


# ================================================================== backfill ==

def test_json_api_history_backfill(router, settings, db, make_cfg):
    from trending_agent.core.backfill import run_backfill

    def page(req):
        q = dict(req.url.params)
        n = int(q.get("page", 1))
        day = q["from-date"]
        items = [{"id": f"{day}-{n}-{i}", "webTitle": f"Quantum widget story {i}", "webUrl": f"https://g.example/{day}/{n}/{i}",
                  "webPublicationDate": f"{day}T10:00:00Z"} for i in range(3 if n == 1 else 1)]
        return __import__("httpx").Response(200, json={"response": {"results": items}})
    router.add(r"g\.example/api", handler=page)
    cfg = make_cfg("json_api", id="guardian_like", category="news", url="https://g.example/api/search",
                   params={"query": {"page-size": 3}, "items_path": "$.response.results",
                           "mapping": {"native_id": "$.id", "title": "$.webTitle", "url": "$.webUrl",
                                       "published_at": "$.webPublicationDate"},
                           "backfill": {"query": {"from-date": "{date}", "to-date": "{date}"}, "pages": 3,
                                        "page_param": "page", "page_size_hint": 3}})
    s = run_backfill(days=2, sources=[cfg], settings=settings, db=db, client=router.client, show_progress=False)
    assert s.sources[0].status == "ok" and s.sources[0].new == 8           # 2 days x (3 + 1)
    calls = [dict(c.url.params) for c in router.calls]
    assert all(c["from-date"] == c["to-date"] and c["page-size"] == "3" for c in calls) and len(calls) == 4
    days = {r["d"] for r in db.query("SELECT CAST(fetched_at AS DATE) AS d FROM signals")}
    assert len(days) == 2                                                   # stored on their own days
    again = run_backfill(days=2, sources=[cfg], settings=settings, db=db, client=router.client, show_progress=False)
    assert again.sources[0].new == 0


def test_academic_and_gov_history(router, settings, make_cfg, fixture_text):
    from trending_agent.core import registry
    router.add(r"export\.arxiv\.org", text=fixture_text("arxiv_feed.xml"))
    router.add(r"federalregister\.gov", json={"results": [{"title": "A rule", "document_number": "2026-1",
                                                          "publication_date": "2026-06-10", "html_url": "https://fr/1"}]})
    arx = registry.build(make_cfg("academic", category="academic", schedule="every 6h",
                                  params={"provider": "arxiv", "categories": ["cs.AI"], "max_results": 50}),
                         settings=settings, client=router.client)
    assert arx.supports_history() and arx.history(date(2026, 6, 10))
    q = dict(router.calls[-1].url.params)
    assert "submittedDate:[202606100000 TO 202606102359]" in q["search_query"] and q["max_results"] == "200"
    assert arx._window is None                                              # live fetch unaffected afterwards
    fr = registry.build(make_cfg("gov", category="government", params={"provider": "federal_register"}),
                        settings=settings, client=router.client)
    assert fr.supports_history() and len(fr.history(date(2026, 6, 10))) == 1
    assert ("conditions[publication_date][is]", "2026-06-10") in router.calls[-1].url.params.multi_items()
    s2 = registry.build(make_cfg("academic", category="academic", params={"provider": "semantic_scholar"}),
                        settings=settings, client=router.client)
    assert not s2.supports_history()
