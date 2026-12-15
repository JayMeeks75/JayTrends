"""Tests for the 0.2.1 fixes: secret redaction, 429 waits, even spacing, RSS cooldown and
conditional GET, GDELT boilerplate names, blocklist at detection time, Ollama fallback, report floor."""
from __future__ import annotations

import logging
from datetime import UTC

import httpx
import pytest

from trending_agent.core import retry
from trending_agent.core.logging_setup import RedactFilter, RedactingFormatter, redact
from trending_agent.core.rate_limiter import RateLimiter

RFC822_NOW = "Sat, 28 Nov 2026 10:00:00 GMT"
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Something new happened</title><link>https://ex.com/a</link><guid>a</guid>
<pubDate>{now}</pubDate></item></channel></rss>"""


# ------------------------------------------------------------------ redact --

@pytest.mark.parametrize("raw, hidden", [
    ("https://api.nytimes.com/x.json?api-key=31490fab-ad0e", "31490fab"),
    ("https://h/x?q=a&apikey=SECRET1&b=2", "SECRET1"),
    ("https://h/x?token=abc.def&x=1", "abc.def"),
    ("Authorization: Bearer sk-1234567890abcdef", "sk-1234567890abcdef"),
    ("client_secret=hush", "hush"),
])
def test_redact_hides_secrets(raw, hidden):
    out = redact(raw)
    assert hidden not in out and "***" in out


def test_redact_keeps_normal_urls():
    url = "https://api.gdeltproject.org/api/v2/doc/doc?query=tariffs&mode=artlist"
    assert redact(url) == url


def test_log_lines_are_redacted():
    rec = logging.LogRecord("t", logging.WARNING, __file__, 1, "error: HTTP 401: %s", ("https://x/y?api-key=k123",), None)
    assert RedactFilter().filter(rec)
    assert "k123" not in RedactingFormatter("%(message)s").format(rec)


def test_collector_error_is_redacted(router, collect):
    router.add(r"secret\.example", status=401)
    r = collect("json_api", url="https://secret.example/v1?api-key=TOPSECRET", category="news",
                params={"items": "$.results", "fields": {"title": "$.t"}})
    assert r.status == "error" and "TOPSECRET" not in r.error


# --------------------------------------------------------------- 429 waits --

def _resp(status, headers=None):
    return httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://h/x"))


def test_429_without_retry_after_waits_longer():
    waits: list[float] = []
    seq = iter([_resp(429), _resp(429), _resp(200)])
    retry.retry_call(lambda: next(seq), max_retries=3, sleep=waits.append, min_429=10)
    assert waits[0] >= 10 and waits[1] >= 20


def test_429_honors_retry_after():
    waits: list[float] = []
    seq = iter([_resp(429, {"Retry-After": "3"}), _resp(200)])
    retry.retry_call(lambda: next(seq), max_retries=2, sleep=waits.append, min_429=10)
    assert waits == [3.0]


def test_503_keeps_short_backoff():
    waits: list[float] = []
    seq = iter([_resp(503), _resp(200)])
    retry.retry_call(lambda: next(seq), max_retries=2, sleep=waits.append, min_429=10)
    assert waits[0] < 5


# ------------------------------------------------------------------- burst --

def test_burst_one_spaces_requests():
    waits: list[float] = []
    lim = RateLimiter.from_limits("g", {"per_minute": 12, "burst": 1}, sleep=waits.append)
    lim.acquire()
    lim.acquire()
    assert waits and waits[0] == pytest.approx(5.0, abs=0.2)


def test_default_burst_unchanged():
    waits: list[float] = []
    lim = RateLimiter.from_limits("g2", {"per_minute": 12}, sleep=waits.append)
    for _ in range(5):
        lim.acquire()
    assert not waits


# ---------------------------------------------------------------- rss feeds --

def test_rss_feed_cools_down_after_repeated_failures(router, collect):
    router.add(r"good\.example", text=RSS.format(now=RFC822_NOW))
    router.add(r"bad\.example", status=403)
    params = {"feeds": [{"name": "good", "url": "https://good.example/rss"},
                        {"name": "bad", "url": "https://bad.example/rss"}],
              "feed_fail_limit": 2, "max_age_days": 100000}
    for _ in range(2):
        collect("rss", id="news_t", category="news", params=params)
    assert router.count(r"bad\.example") == 2
    r = collect("rss", id="news_t", category="news", params=params)
    assert r.status == "ok"
    assert router.count(r"bad\.example") == 2          # skipped while cooling down


def test_rss_failure_count_resets_on_success(router, collect):
    state = {"ok": False}

    def flaky(req):
        return httpx.Response(200, text=RSS.format(now=RFC822_NOW)) if state["ok"] else httpx.Response(500)
    router.add(r"flaky\.example", handler=flaky)
    router.add(r"good\.example", text=RSS.format(now=RFC822_NOW))
    params = {"feeds": [{"name": "flaky", "url": "https://flaky.example/rss"},
                        {"name": "good", "url": "https://good.example/rss"}],
              "feed_fail_limit": 2, "max_age_days": 100000}
    collect("rss", id="news_f", category="news", params=params)
    state["ok"] = True
    collect("rss", id="news_f", category="news", params=params)
    state["ok"] = False
    collect("rss", id="news_f", category="news", params=params)     # 1 failure again, not 2
    collect("rss", id="news_f", category="news", params=params)     # now 2 -> cooling
    before = router.count(r"flaky\.example")
    collect("rss", id="news_f", category="news", params=params)
    assert router.count(r"flaky\.example") == before


def test_rss_conditional_get_and_304(router, collect):
    seen: list[dict] = []

    def handler(req):
        seen.append(dict(req.headers))
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, text=RSS.format(now=RFC822_NOW),
                              headers={"ETag": '"v1"', "Last-Modified": RFC822_NOW})
    router.add(r"cond\.example", handler=handler)
    params = {"feeds": [{"name": "cond", "url": "https://cond.example/rss"}], "max_age_days": 100000}
    r1 = collect("rss", id="news_c", category="news", params=params)
    r2 = collect("rss", id="news_c", category="news", params=params)
    assert r1.status == "ok" and len(r1.signals) == 1
    assert r2.status == "ok" and r2.signals == []
    assert seen[1].get("if-none-match") == '"v1"' and seen[1].get("if-modified-since") == RFC822_NOW


def test_blocked_feeds_are_disabled():
    from trending_agent.core.config import load_yaml
    feeds = {f["name"]: f for f in load_yaml("feeds/news_rss")["feeds"]}
    assert feeds["stat_news"].get("enabled") is False and feeds["the_hindu"].get("enabled") is False


# ------------------------------------------------------------------- gdelt --

def test_gkg_drops_share_button_orgs(make_cfg, settings):
    from trending_agent.collectors import gdelt
    from trending_agent.core import registry
    c = registry.build(make_cfg("gdelt", category="news", params={"mode": "gkg"}), settings=settings)
    row = [""] * 30
    row[gdelt.C_ID], row[gdelt.C_URL] = "1", "https://ex.com/a"
    row[gdelt.C_V2ORGS] = "Twitter,10;Facebook,20;Acme Robotics,30"
    row[gdelt.C_V2PERSONS] = "Jane Doe,5"
    sig = c._gkg_row(row, 8)
    assert "Acme Robotics" in sig.text and "Twitter" not in sig.text and "Facebook" not in sig.text


# --------------------------------------------------------------- blocklist --

def test_company_suffixes_are_ignored():
    from trending_agent.detection.engine import _ignored_terms
    ignored = _ignored_terms()
    assert {"llc", "inc", "ltd", "corp"} <= ignored


# ------------------------------------------------------------------ ollama --

def test_ollama_falls_back_to_pulled_model():
    from trending_agent.intelligence.llm_client import LLMClient, pick_installed_model
    tags = {"models": [{"name": "nomic-embed-text:latest"}, {"name": "llama3.1:8b"}]}
    c = LLMClient("ollama", "http://llm.local", "llama3.2:3b", fallback_model=True,
                  client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=tags))))
    assert c.available() and c.model == "llama3.1:8b"
    assert pick_installed_model("qwen2.5:7b", {"nomic-embed-text:latest"}) == ""


# ------------------------------------------------------------ report floor --

def test_report_fills_to_min_trends_with_runner_ups(monkeypatch, settings):
    from datetime import datetime

    from trending_agent.core.models import Trend
    from trending_agent.detection.engine import DetectionResult
    from trending_agent.output import report_md

    now = datetime.now(UTC)

    def t(i, runner=False):
        return Trend(trend_id=f"t{i}", label=f"T{i}", terms=[f"t{i}"], first_seen=now, last_seen=now,
                     lifecycle_stage="emerging", score=50 - i, max_z=5, velocity=1, sources=["a", "b"],
                     categories=["news"], signals={"runner_up": True} if runner else {})
    res = DetectionResult(trends=[t(i) for i in range(3)], as_of=now,
                          runner_ups=[t(i, True) for i in range(10, 20)])
    monkeypatch.setattr("trending_agent.detection.engine.detect", lambda *a, **k: res)
    settings.min_trends = 10

    class FakeDB:
        def query(self, *a, **k):
            return []

        def scalar(self, *a, **k):
            return 0
    for name in ("load_series", "watchlist_movers"):
        monkeypatch.setattr(report_md, name, lambda *a, **k: [])
    monkeypatch.setattr("trending_agent.intelligence.explain.evidence", lambda *a, **k: [])
    monkeypatch.setattr("trending_agent.intelligence.explain.why", lambda *a, **k: "")
    monkeypatch.setattr("trending_agent.clustering.cluster.related_labels", lambda *a, **k: [])
    monkeypatch.setattr("trending_agent.monitoring.source_health.source_health", lambda *a, **k: [])
    data = report_md.gather(FakeDB(), top=25, settings=settings, save=False, summarize=False)
    assert len(data.trends) == 10
    assert sum(1 for x in data.trends if report_md.is_runner_up(x)) == 7
    text = report_md.render(data)
    assert "## Top trends (10)" in text and "◇" in text


def test_pick_runner_ups_skips_weak_and_overlapping():
    from datetime import datetime

    from trending_agent.core.models import Trend
    from trending_agent.scoring.rank import pick_runner_ups
    now = datetime.now(UTC)

    def t(label, score, sources):
        return Trend(trend_id=label.lower(), label=label, terms=[label.lower()], first_seen=now, last_seen=now,
                     lifecycle_stage="emerging", score=score, max_z=5, velocity=1, sources=sources,
                     categories=["government"], signals={"runner_up": True})
    cands = [t("Native American Graves Protection and Repatriation Act", 51, ["federal_register"]),
             t("Brazil", 19, ["openalex_new", "pubmed_new"]),
             t("Brazil Senate", 18, ["a", "b"]),
             t("theory", 30, ["arxiv", "hn"]),
             t("CA", 30, ["a", "b"]),
             t("Gaza", 16, ["guardian", "pubmed"])]
    got = [x.label for x in pick_runner_ups(cands, 5)]
    assert got == ["Brazil", "Gaza"]
