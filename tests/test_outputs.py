"""
tests/test_outputs.py

Weeks 6-7: geo tagging, sentiment, LLM client, summaries, evidence, clustering, alerts,
HTML report, API, export, retention, source health, metrics, validation and the new CLI commands.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from trending_agent.core.models import Signal, TermObservation, Trend, make_id
from trending_agent.storage.db import Database

NOW = datetime(2026, 6, 15, 18, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


def seed_story(db, now=NOW):
    """Two terms from one story (Air Force + Cloud One) and one unrelated term, with items and counts."""
    items = [
        ("news_a", "news", "a1", "Hackers breach Air Force Cloud One platform", 900),
        ("news_b", "news", "b1", "Air Force confirms Cloud One data breach", 300),
        ("soc_a", "social", "s1", "Cloud One breach: what the Air Force leak means", 50),
        ("soc_a", "social", "s2", "Air Force Cloud One outage thread", 10),
        ("news_a", "news", "a2", "Heat pump sales jump as winter arrives", 400),
        ("soc_a", "social", "s3", "Anyone else buying a heat pump this winter?", 20),
    ]
    sigs = [Signal.build(src, cat, native_id=nid, url=f"https://{src}.example/{nid}", title=title,
                         fetched_at=now - timedelta(hours=2), published_at=now - timedelta(hours=3),
                         metrics={"score": eng}) for src, cat, nid, title, eng in items]
    db.insert_signals(sigs)
    ids = {nid: make_id(src, nid) for src, _, nid, _, _ in items}
    today = now.replace(hour=0)
    terms = {"air force": ["a1", "b1", "s1", "s2"], "cloud one": ["a1", "b1", "s1", "s2"], "heat pump": ["a2", "s3"]}
    for term, nids in terms.items():
        db.upsert_terms([(term, term.title(), "entity")], seen_at=now)
        for src in {n[0] for n in items if n[2] in nids}:
            mine = [ids[n] for n in nids if any(i[0] == src and i[2] == n for i in items)]
            db.upsert_term_obs([TermObservation(term_id=term, source=src, bucket_start=today + timedelta(hours=15),
                                                count=len(mine), weighted_count=len(mine), sample_signal_ids=mine)], "1h")
            hist = [TermObservation(term_id=term, source=src, bucket_start=today - timedelta(days=d), count=2,
                                    weighted_count=2) for d in range(1, 30)]
            db.upsert_term_obs(hist + [TermObservation(term_id=term, source=src, bucket_start=today, count=20,
                                                       weighted_count=20, sample_signal_ids=mine)], "1d")
    mk = lambda tid, score: Trend(trend_id=tid, label=tid.title(), terms=[tid], first_seen=now - timedelta(days=1),
                                  score=score, max_z=8, categories=["news", "social"], sources=["news_a", "soc_a"],
                                  lifecycle_stage="rising")
    return [mk("air force", 85), mk("cloud one", 70), mk("heat pump", 60)]


# ===================================================================== geo ==

def test_geo_countries():
    from trending_agent.processing.geo import countries_in, tag_regions
    assert countries_in("Tokyo stocks rally as yen weakens") == ["JP"]
    assert countries_in("US-China trade talks") == ["US", "CN"]
    assert countries_in("Let us know") == [] and countries_in("Georgia election") == []
    assert countries_in("New South Wales fires") == ["AU"] and countries_in("Floods in Wales") == ["GB"]
    sigs = [Signal.build("x", "news", native_id=str(i), title=t, region=r) for i, (t, r) in enumerate(
        [("Kenya floods displace thousands", "global"), ("US and EU talks", "global"), ("Paris fashion week", "US")])]
    assert [s.region for s in tag_regions(sigs)] == ["KE", "US", "US"]   # 2nd: 1 country (EU isn't one); 3rd: kept


# =============================================================== sentiment ==

def test_sentiment_lexicon(monkeypatch):
    from trending_agent.extraction import sentiment as se
    monkeypatch.setattr(se, "_vader", lambda: None)
    assert se.score("Huge recall after battery fires") < -0.3
    assert se.score("Apple stock soars to a record") > 0.3
    assert se.score("not bad at all") > 0 > se.score("not good")
    assert se.score("The meeting is on Tuesday") == 0
    out = se.add_sentiment([Signal.build("x", "news", native_id="1", title="Great win", lang="en"),
                            Signal.build("x", "news", native_id="2", title="Gran victoria", lang="es")])
    assert "sentiment" in out[0].metrics and "sentiment" not in out[1].metrics
    assert se.mood([0.5, 0.4]) == "positive" and se.mood([-0.6, 0.6, -0.5, 0.5]) == "mixed" and se.mood([]) == ""


# ====================================================================== LLM ==

def _llm(handler, provider="ollama"):
    from trending_agent.intelligence.llm_client import LLMClient
    return LLMClient(provider, "http://llm.local" + ("/v1" if provider == "openai" else ""), "m1",
                     client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_llm_client_ollama_and_openai():
    def ollama(req):
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "m1:latest"}]})
        body = json.loads(req.content)
        assert body["model"] == "m1" and body["system"] == "sys" and body["stream"] is False
        return httpx.Response(200, json={"response": "  hello  "})
    c = _llm(ollama)
    assert c.available() and c.generate("hi", system="sys") == "hello"

    def openai(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        assert json.loads(req.content)["messages"][0]["role"] == "system"
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok!"}}]})
    o = _llm(openai, "openai")
    assert o.available() and o.generate("hi", system="sys") == "ok!"


def test_llm_unavailable_and_errors():
    from trending_agent.intelligence.llm_client import LLMError
    down = _llm(lambda req: httpx.Response(200, json={"models": [{"name": "other"}]}))
    assert down.available() is False
    broken = _llm(lambda req: httpx.Response(500))
    with pytest.raises(LLMError):
        broken.generate("x", retries=0)


# ======================================================== evidence / summary ==

def test_evidence_and_why(db):
    from trending_agent.intelligence.explain import evidence, why
    trends = seed_story(db)
    ev = evidence(db, trends[0], limit=3, now=NOW)
    assert len(ev) == 3 and len({e.source for e in ev}) == 3        # one per source first
    assert ev[0].title and ev[0].url.startswith("https://")
    line = why(db, trends[0], now=NOW)
    assert "mentions/day vs a normal" in line and "news, social" in line


def test_summaries_fallback_llm_and_cache(db):
    from trending_agent.intelligence.summarize import summarize_trends
    trends = seed_story(db)
    db.upsert_trends(trends)
    n = summarize_trends(db, trends[:1], llm=False, now=NOW)
    assert n["fallback"] == 1 and trends[0].summary.startswith("Rising in news, social; e.g.")
    assert db.scalar("SELECT summary FROM trends WHERE trend_id = 'air force'") == trends[0].summary

    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"response": "Sure, here is the summary: Hackers breached the "
                                                     "Air Force's Cloud One platform, exposing military data."})
    llm = _llm(handler)
    n = summarize_trends(db, trends[:1], llm=llm, now=NOW)
    assert n["llm"] == 1 and trends[0].summary.startswith("Hackers breached")      # preamble stripped
    assert "Hackers breach Air Force Cloud One platform" in json.loads(calls[0].content)["prompt"]
    n = summarize_trends(db, trends[:1], llm=llm, now=NOW + timedelta(hours=1))
    assert n["cached"] == 1 and len(calls) == 1                                    # not asked again


# ============================================================== clustering ==

def test_embedder_and_grouping(db, settings):
    from trending_agent.clustering.cluster import group_trends, related_labels
    from trending_agent.clustering.embed import HashingEmbedder, cosine_matrix
    v = HashingEmbedder().encode(["Nvidia earnings beat estimates", "Nvidia earnings top estimates", "Heat pump sale"])
    sim = cosine_matrix(v)
    assert sim[0, 1] > 0.5 > sim[0, 2]

    settings.clustering = {"enabled": True, "embedder": "hashing"}
    trends = seed_story(db)
    merged = group_trends(db, trends, settings, now=NOW)
    assert [t.trend_id for t in merged] == ["air force", "heat pump"]
    assert merged[0].terms == ["air force", "cloud one"] and related_labels(db, merged[0]) == ["Cloud One"]
    settings.clustering = {"enabled": False}
    assert len(group_trends(db, trends, settings, now=NOW)) == 3


# ================================================================== alerts ==

def test_alerts_find_cooldown_and_send(db, settings, env, monkeypatch):
    from trending_agent.output import alerts as al
    trends = seed_story(db)
    settings.thresholds.alert_score = 80
    found = al.find_alerts(db, trends, settings, now=NOW, include_watchlist=False, include_sources=False)
    assert [a.key for a in found] == ["trend:air force"]

    env(DISCORD_WEBHOOK_URL="https://discord.example/hook", SLACK_WEBHOOK_URL="https://slack.example/hook",
        NTFY_TOPIC="topic")
    monkeypatch.delenv("SMTP_HOST", raising=False)
    sent = []

    def handler(req):
        sent.append((req.url.host, json.loads(req.content) if req.url.host != "ntfy.sh" else req.content.decode()))
        return httpx.Response(204)
    res = al.send_alerts(found, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert res == {"discord": "ok", "slack": "ok", "ntfy": "ok"}
    hosts = [h for h, _ in sent]
    assert hosts == ["discord.example", "slack.example", "ntfy.sh"]
    assert sent[0][1]["embeds"][0]["title"].endswith("Air Force") and "Air Force" in sent[1][1]["text"]
    again = al.find_alerts(db, trends, settings, now=NOW + timedelta(hours=1), include_watchlist=False,
                           include_sources=False)
    assert again == []                                              # cooldown
    trends[0].score = 96
    assert len(al.find_alerts(db, trends, settings, now=NOW + timedelta(hours=1), include_watchlist=False,
                              include_sources=False)) == 1          # +10 points re-alerts


def test_alert_channel_failure_is_reported(env, monkeypatch):
    from trending_agent.output import alerts as al
    for k in ("SLACK_WEBHOOK_URL", "NTFY_TOPIC", "SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    env(DISCORD_WEBHOOK_URL="https://discord.example/hook")
    res = al.send_alerts([al.test_alert()], client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(401))), mark=False)
    assert res["discord"].startswith("error: HTTPStatusError")


def test_email_alert(env, monkeypatch):
    from trending_agent.output import alerts as al
    for k in ("DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "NTFY_TOPIC"):
        monkeypatch.delenv(k, raising=False)
    env(SMTP_HOST="smtp.example", SMTP_PORT="587", SMTP_USER="me@example.com", SMTP_PASSWORD="pw",
        ALERT_EMAIL_TO="you@example.com")
    box = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            box["host"] = (host, port)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def starttls(self):
            box["tls"] = True
        def login(self, u, p):
            box["login"] = u
        def send_message(self, msg):
            box["msg"] = msg
    monkeypatch.setattr(al.smtplib, "SMTP", FakeSMTP)
    assert al.send_alerts([al.test_alert()], mark=False) == {"email": "ok"}
    assert box["host"] == ("smtp.example", 587) and box["tls"] and box["msg"]["To"] == "you@example.com"


# ============================================================= HTML report ==

def test_html_report(db, settings):
    from trending_agent.intelligence.explain import evidence
    from trending_agent.output.report_html import render_html, svg_chart
    from trending_agent.output.report_md import ReportData, render
    trends = seed_story(db)
    trends[0].summary = "Hackers <b>breached</b> a platform."
    d = ReportData(day=NOW.date(), as_of=NOW, tz="UTC", trends=trends, history_days=30,
                   stats={"signals_24h": 10, "sources_24h": 3})
    d.series = {t.trend_id: [2] * 13 + [20] for t in trends}
    d.evidence = {t.trend_id: evidence(db, t, now=NOW) for t in trends}
    d.why = {"air force": "20 mentions/day vs a normal 2/day"}
    d.related = {"air force": ["Cloud One"]}
    html = render_html(d)
    assert html.startswith("<!DOCTYPE html>") and "Top trends (3)" in html and "<svg" in html
    assert "&lt;b&gt;breached&lt;/b&gt;" in html and "<b>breached</b>" not in html     # escaped
    assert "Also: Cloud One" in html and "news_a.example/a1" in html
    md = render(d)
    assert "also: Cloud One" in md and "Hackers breach Air Force Cloud One platform" in md
    assert svg_chart([]).startswith("<svg") and "polyline" in svg_chart([1, 2, 3])


def test_write_reports_both_files(db, settings, monkeypatch):
    from trending_agent.output.report_md import write_reports
    seed_story(db)
    monkeypatch.setattr("trending_agent.intelligence.summarize.get_llm", lambda: None)
    paths, data = write_reports(db, settings=settings)
    assert [p.suffix for p in paths] == [".md", ".html"] and all(p.exists() for p in paths)


# ===================================================================== API ==

def test_api(db, settings, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from trending_agent.output.api import create_app
    trends = seed_story(db)
    trends[0].regions = ["US"]
    db.upsert_trends(trends)
    monkeypatch.setattr("trending_agent.output.api.get_settings", lambda: settings)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8000")
    assert c.get("/health").json()["status"] == "ok"
    r = c.get("/trends", params={"min_score": 65, "days": 3650}).json()
    assert [t["trend_id"] for t in r] == ["air force", "cloud one"] and r[0]["categories"] == ["news", "social"]
    assert [t["trend_id"] for t in c.get("/trends", params={"region": "us", "days": 3650}).json()] == ["air force"]
    assert c.get("/trends", params={"category": "news", "days": 3650}).status_code == 200
    one = c.get("/trends/air force").json()
    assert len(one["series_30d"]) == 30 and "evidence" in one and "why" in one and one["related"] == []
    assert c.get("/trends/nope").status_code == 404
    term = c.get("/terms/Heat Pump").json()
    assert term["term_id"] == "heat pump" and term["label"] == "Heat Pump"
    assert c.get("/terms/never-seen-xyz").status_code == 404
    assert c.get("/search", params={"q": "heat"}).json()[0]["term_id"] == "heat pump"
    assert c.get("/sources").status_code == 200 and "totals" in c.get("/metrics").json()
    assert c.get("/reports/latest").status_code == 404
    (settings.paths.reports_dir / "2026-06-15.md").parent.mkdir(parents=True, exist_ok=True)
    (settings.paths.reports_dir / "2026-06-15.md").write_text("# hi")
    assert c.get("/reports/latest", params={"format": "md"}).text == "# hi"
    assert c.get("/reports/bad-date").status_code == 400


# ==================================================================== export ==

def test_export(db, settings, tmp_path):
    from trending_agent.output.export import export
    trends = seed_story(db)
    db.upsert_trends(trends)
    p, n = export(db, "trends", "csv", tmp_path / "t.csv", days=3650, settings=settings)
    text = p.read_text(encoding="utf-8-sig")
    assert n == 3 and text.splitlines()[0].startswith("trend_id,label,score") and '"[""news"", ""social""]"' in text
    p, n = export(db, "series", "json", None, days=3650, term="Heat Pump", settings=settings)
    rows = json.loads(p.read_text())
    assert n == len(rows) > 0 and rows[0]["term_id"] == "heat pump" and p.parent.name == "exports"
    _, n = export(db, "signals", "csv", tmp_path / "s.csv", days=3650, source="soc_a", settings=settings)
    assert n == 3
    with pytest.raises(ValueError):
        export(db, "nope", settings=settings)


# =========================================================== retention etc ==

def test_retention(db, settings):
    from trending_agent.storage.raw_store import RawStore
    from trending_agent.storage.retention import run_retention
    raw = RawStore(settings.paths.raw_dir)
    raw.write("src", [{"a": 1}], when=NOW - timedelta(days=200))
    raw.write("src", [{"a": 2}], when=NOW - timedelta(days=1))
    db.insert_signals([Signal.build("src", "news", native_id=str(i), title=f"t{i}", fetched_at=NOW - timedelta(days=d))
                       for i, d in enumerate((300, 200, 5))])
    db.upsert_term_obs([TermObservation(term_id="x", source="src", bucket_start=NOW - timedelta(days=d), count=1,
                                        weighted_count=1) for d in (90, 10)], "1h")
    db.upsert_term_obs([TermObservation(term_id="x", source="src", bucket_start=NOW - timedelta(days=400), count=1,
                                        weighted_count=1)], "1d")
    dry = run_retention(db, settings, dry_run=True, now=NOW)
    assert (dry.raw_files, dry.signals, dry.hourly_rows) == (1, 2, 1) and db.scalar("SELECT count(*) FROM signals") == 3
    run_retention(db, settings, now=NOW)
    assert db.scalar("SELECT count(*) FROM signals") == 1
    assert db.scalar("SELECT count(*) FROM term_obs WHERE bucket_size = '1h'") == 1
    assert db.scalar("SELECT count(*) FROM term_obs WHERE bucket_size = '1d'") == 1      # daily kept forever
    assert len(list(settings.paths.raw_dir.glob("*/*.gz"))) == 1


def test_source_health_states(db, make_cfg, monkeypatch):
    from trending_agent.collectors.base import CollectResult
    from trending_agent.monitoring.source_health import problems, source_health
    monkeypatch.delenv("NO_KEY_HERE", raising=False)
    now = datetime.now(UTC)
    cfgs = [make_cfg("rss", id="good", schedule="every 1h"), make_cfg("rss", id="broken", schedule="every 1h"),
            make_cfg("rss", id="old", schedule="every 1h"), make_cfg("rss", id="nokey", auth_env=["NO_KEY_HERE"]),
            make_cfg("rss", id="off", enabled=False), make_cfg("rss", id="new")]

    def run(src, status, ago_h, new=5, err=""):
        db.record_run(CollectResult(source=src, category="news", started_at=now - timedelta(hours=ago_h),
                                    elapsed=2.0, status=status, error=err, requests=3), new_count=new)
    run("good", "ok", 0.5)
    run("broken", "ok", 10)
    for h in (3, 2, 1):
        run("broken", "error", h, 0, "HTTP 500")
    run("old", "ok", 30)
    by = {h.source: h for h in source_health(db, sources=cfgs, now=now)}
    assert by["good"].state == "ok" and by["good"].avg_new == 5
    assert by["broken"].state == "failing" and by["broken"].streak == 3 and "HTTP 500" in by["broken"].problem
    assert by["old"].state == "stale" and by["nokey"].state == "skipped" and by["off"].state == "disabled"
    assert by["new"].state == "never_run"
    assert {h.source for h in problems(db, sources=cfgs, now=now)} == {"broken", "old"}


def test_metrics(db, settings):
    from trending_agent.collectors.base import CollectResult
    from trending_agent.monitoring.metrics import collect_metrics, human_bytes
    now = datetime.now(UTC)
    db.record_run(CollectResult(source="a", category="news", started_at=now, elapsed=3, signals=[]), new_count=7)
    m = collect_metrics(db, days=7, settings=settings, now=now)
    assert m.totals["new"] == 7 and m.totals["runs"] == 1 and "db_bytes" in m.storage
    assert human_bytes(500) == "500 B" and human_bytes(2048) == "2.0 KB"


def test_validate_sources(router, settings, make_cfg, fixture_json, monkeypatch):
    from trending_agent.monitoring.validate import validate_sources
    monkeypatch.delenv("NO_KEY_HERE", raising=False)
    router.add(r"downloads/point/last-day/react", json={"downloads": 5})
    router.add(r"empty\.example", json=[])
    router.add(r"broken\.example", status=500)
    cfgs = [make_cfg("package_registry", id="npm", category="developer", params={"registry": "npm", "packages": ["react"]}),
            make_cfg("json_api", id="empty", url="https://empty.example/x", params={"mapping": {"title": "$.t"}}),
            make_cfg("json_api", id="broken", url="https://broken.example/x", params={"mapping": {"title": "$.t"}}),
            make_cfg("json_api", id="nokey", auth_env=["NO_KEY_HERE"], url="https://x.example"),
            make_cfg("nonexistent_type", id="weird")]
    checks = {c.source: c for c in validate_sources(sources=cfgs, settings=settings, client=router.client,
                                                     show_progress=False)}
    assert checks["npm"].status == "ok" and checks["npm"].sample == "react"
    assert checks["empty"].status == "empty" and checks["broken"].status == "error"
    assert checks["nokey"].status == "skipped" and checks["weird"].status == "no_collector"


# ===================================================================== CLI ==

def test_cli_commands(tmp_path, monkeypatch, settings):
    from typer.testing import CliRunner

    import trending_agent.storage.db as dbmod
    from trending_agent.cli import app
    d = Database(tmp_path / "cli.duckdb")
    trends = seed_story(d)
    d.upsert_trends(trends)
    monkeypatch.setattr(dbmod, "_db", d)
    monkeypatch.setattr("trending_agent.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.storage.retention.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.monitoring.metrics.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.output.export.get_settings", lambda: settings)
    run = CliRunner().invoke
    r = run(app, ["export", "trends", "-o", str(tmp_path / "x.csv"), "--days", "3650"])
    assert r.exit_code == 0 and "3 rows" in r.output
    assert run(app, ["export", "nope"]).exit_code != 0
    r = run(app, ["cleanup", "--dry-run"])
    assert r.exit_code == 0 and "Would delete" in r.output
    r = run(app, ["stats"])
    assert r.exit_code == 0 and "Disk:" in r.output
    for k in ("DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL", "NTFY_TOPIC", "SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    r = run(app, ["alerts", "--test"])
    assert r.exit_code == 1 and "none set up" in r.output
    dbmod._db = None
    d.close()


def test_backup(db, settings, tmp_path):
    import zipfile

    from trending_agent.storage.backup import run_backup
    from trending_agent.storage.db import StateStore
    settings.paths.state_db = tmp_path / "state.sqlite"
    st = StateStore(settings.paths.state_db)
    st.set("k", {"v": 1})
    seed_story(db)
    paths = [run_backup(db, settings, keep=2, dest_dir=tmp_path / "bk", now=NOW + timedelta(minutes=i)) for i in range(3)]
    left = sorted((tmp_path / "bk").glob("*.zip"))
    assert left == paths[1:]                                        # oldest pruned
    names = zipfile.ZipFile(paths[-1]).namelist()
    assert "t.duckdb" in names and "state.sqlite" in names and "RESTORE.txt" in names
    out = tmp_path / "restore"
    zipfile.ZipFile(paths[-1]).extractall(out)
    restored = Database(out / "t.duckdb")
    assert restored.scalar("SELECT count(*) FROM signals") == 6
    restored.close()
    st.close()


def test_api_blocks_cross_site_and_foreign_hosts(db, monkeypatch):
    """Other websites can't drive the local API through the browser (CSRF / DNS rebinding)."""
    from fastapi.testclient import TestClient

    from trending_agent.output.api import create_app
    monkeypatch.delenv("API_HOST", raising=False)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8000")
    assert c.get("/health").status_code == 200                                   # normal use
    assert c.post("/api/refresh", headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200
    assert c.post("/api/refresh").status_code == 200                              # curl / scripts
    assert c.post("/api/refresh", headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/refresh", headers={"Origin": "null"}).status_code == 403
    assert c.get("/health", headers={"Host": "evil.example"}).status_code == 403  # DNS rebinding
    monkeypatch.setenv("API_HOST", "0.0.0.0")                                     # Docker / LAN
    c2 = TestClient(create_app(db), base_url="http://192.168.1.20:8000")
    assert c2.get("/health").status_code == 200


def test_cli_commands_run_inside_the_server(db, monkeypatch, settings):
    """`trend report` etc. work while `trend run --serve` holds the database."""
    from fastapi.testclient import TestClient

    from trending_agent.output.api import cli_token_path, create_app
    monkeypatch.setattr("trending_agent.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.output.api.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.storage.db.get_db", lambda: db)
    monkeypatch.delenv("API_HOST", raising=False)
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8000")
    token = cli_token_path(settings).read_text().strip()
    r = c.post("/api/cli", json={"args": ["version"]}, headers={"X-Trend-Token": token})
    assert r.status_code == 200 and r.json()["exit_code"] == 0 and "trending-agent" in r.json()["output"]
    r = c.post("/api/cli", json={"args": ["stats", "--days", "1"]}, headers={"X-Trend-Token": token})
    assert r.status_code == 200 and r.json()["exit_code"] == 0, r.json()
    assert c.post("/api/cli", json={"args": ["version"]}).status_code == 403            # no token
    assert c.post("/api/cli", json={"args": ["version"]}, headers={"X-Trend-Token": "x"}).status_code == 403
    assert c.post("/api/cli", json={"args": ["run"]}, headers={"X-Trend-Token": token}).status_code == 400


def test_forward_to_server_prints_and_exits(monkeypatch, settings, capsys):
    import httpx
    import pytest

    from trending_agent import cli
    from trending_agent.output.api import cli_token_path
    monkeypatch.setattr("trending_agent.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("trending_agent.output.api.get_settings", lambda: settings)
    monkeypatch.delenv("TREND_FORWARDED", raising=False)
    cli_token_path(settings).parent.mkdir(parents=True, exist_ok=True)
    cli_token_path(settings).write_text("tok")
    seen = {}

    def fake_post(url, json, headers, timeout):
        seen.update(url=url, json=json, token=headers["X-Trend-Token"])
        return httpx.Response(200, json={"exit_code": 0, "output": "Report written: x.md\n"})

    monkeypatch.setattr(httpx, "post", fake_post)
    with pytest.raises(SystemExit) as ex:
        cli._forward_to_server(["report", "--top", "5"])
    assert ex.value.code == 0 and seen["json"] == {"args": ["report", "--top", "5"]} and seen["token"] == "tok"
    assert "Report written" in capsys.readouterr().out
    assert cli._forward_to_server(["run"]) is False                                   # never forwarded

    def down(*a, **k):
        raise httpx.ConnectError("no server")
    monkeypatch.setattr(httpx, "post", down)
    assert cli._forward_to_server(["report"]) is False                                # no server: normal message
