"""Content creation (v0.3): fact packs, drafts, checks, store/files, pipeline, publishing, metrics, API."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from trending_agent.content.config import load_content_config
from trending_agent.content.factpack import FactPack, Headline, numbers_in
from trending_agent.content.formats import Draft, render_markdown
from trending_agent.content.guard import check, has_errors
from trending_agent.core.models import Trend
from trending_agent.intelligence.explain import Evidence
from trending_agent.storage.db import Database

NOW = datetime(2026, 11, 28, 13, 0, tzinfo=UTC)
DAY = date(2026, 11, 28)
HEADS = [("Grizzlies beat Lakers in NBA Cup group stage thriller", "https://espn.com/a", "rss_espn", "news"),
         ("NBA Cup standings after Friday night", "https://nba.com/b", "google_trends", "search"),
         ("Fans react to NBA Cup courts", "https://bsky.app/c", "bluesky_trends", "social")]


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def _paths(settings, monkeypatch):
    monkeypatch.setattr("trending_agent.core.config.get_settings", lambda: settings)
    for k in ("BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD", "MASTODON_URL", "MASTODON_TOKEN", "WP_URL", "WP_USER",
              "WP_APP_PASSWORD", "DISCORD_WEBHOOK_URL"):
        monkeypatch.delenv(k, raising=False)


def trend(label="NBA Cup", score=66.0, outlook="growing", provisional=False, **kw) -> Trend:
    return Trend(trend_id=label.lower(), label=label, terms=[label.lower()], first_seen=NOW - timedelta(days=1),
                 last_seen=NOW, lifecycle_stage="rising", score=score, max_z=6.4, velocity=1.2,
                 sources=["google_trends", "rss_espn", "bluesky_trends"], categories=["news", "search", "social"],
                 forecast={"outlook": outlook, "growth_7d": 0.62, "confidence": 0.5}, provisional=provisional,
                 signals={"observed_24h": 36, "expected_24h": 1.2, "lift": 31, **kw.pop("signals", {})}, **kw)


@pytest.fixture
def fake_evidence(monkeypatch):
    def ev(db, t, limit=5, now=None):
        return [Evidence(f"id{i}", s, c, title, url, NOW - timedelta(hours=i)) for i, (title, url, s, c)
                in enumerate(HEADS)][:limit]
    monkeypatch.setattr("trending_agent.content.factpack.load_evidence", ev)
    monkeypatch.setattr("trending_agent.content.factpack.load_related", lambda *a, **k: ["Grizzlies"])
    return ev


def seed(db, *trends, note=True):
    db.upsert_trends(list(trends))
    if note:
        for t in trends:
            db.execute("INSERT INTO briefings VALUES (?,?,?,?,?)", [DAY, t.trend_id, "llm", json.dumps({
                "what": f"{t.label} games are drawing big interest", "why_now": "Group-stage games ran Friday night",
                "angle": "News-led: a timely explainer works best", "watch_next": "Quarterfinal matchups",
                "risk": "Sports interest fades fast", "confidence": "medium", "method": "llm"}), NOW])


def pack(**kw) -> FactPack:
    p = FactPack(trend_id="nba cup", label="NBA Cup", day=DAY, score=66, stage="rising", outlook="growing",
                 angle="news", categories=["news", "search"], sources=["espn", "google_trends"],
                 what="NBA Cup games draw interest", why_now="Group games ran Friday", note_method="llm",
                 facts={"mentions in the last 24 h": "36", "7-day growth forecast": "+62%"},
                 headlines=[Headline(i, t, u, s, c) for i, (t, u, s, c) in enumerate(HEADS, 1)])
    for k, v in kw.items():
        setattr(p, k, v)
    return p


class FakeLLM:
    model = "fake:1b"

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts: list[str] = []

    def generate(self, prompt, system="", max_tokens=None, temperature=None, retries=1, json_mode=False):
        self.prompts.append(prompt)
        r = self.replies.pop(0) if self.replies else self.last
        self.last = r
        if isinstance(r, Exception):
            raise r
        return json.dumps(r) if isinstance(r, dict) else r


GOOD_THREAD = {"title": "NBA Cup", "posts": ["The NBA Cup group stage is heating up after Friday's games. [1]",
                                              "Standings searches jumped, with 36 mentions in 24 h. [2]",
                                              "Next up: the quarterfinal matchups. [3]"], "hashtags": ["NBACup"]}


# ---------------------------------------------------------------- factpack --

def test_factpack_from_trend(db, fake_evidence):
    from trending_agent.content.factpack import build_factpack
    seed(db, trend())
    p = build_factpack(db, trend(), DAY, NOW)
    assert p.angle == "news" and p.note_method == "llm" and len(p.headlines) == 3
    assert p.facts["mentions in the last 24 h"] == "36" and p.facts["7-day growth forecast"] == "+62%"
    text = p.prompt_text()
    assert "[1] Grizzlies beat Lakers" in text and "Numbers you may use" in text
    assert {"36", "62", "31", "2026"} <= p.allowed_numbers()


def test_angle_from_category_when_note_is_free_text():
    from trending_agent.content.factpack import angle_key
    t = trend(signals={"spread": ["developer", "news"]})
    assert angle_key("Ship a tutorial now", t) == "developer" and angle_key("Search-led: x", t) == "search"


def test_numbers_in():
    assert numbers_in("36 mentions, +62% and 1,200 views; 3.0x") == {"36", "62", "1200", "3"}


# ------------------------------------------------------------------- guard --

def test_guard_passes_clean_thread():
    d = Draft("thread", "t", "\n\n---\n\n".join(GOOD_THREAD["posts"]), GOOD_THREAD["posts"], method="llm")
    assert not has_errors(check(d, pack(), load_content_config().spec("thread")))


@pytest.mark.parametrize("body, check_name", [
    ("Big news [7] today.", "citations"),
    ("No sources at all here.", "citations"),
    ("See https://evil.example/x [1]", "links"),
    ("It got 9999 mentions [1]", "numbers"),
    ("Grizzlies beat Lakers in NBA Cup group stage thriller says everyone [1]", "copying"),
])
def test_guard_catches(body, check_name):
    d = Draft("newsletter", "t", body, method="fallback")
    probs = check(d, pack(), {"words": [1, 400]})
    assert any(p["check"] == check_name and p["level"] == "error" for p in probs), probs


def test_guard_lengths():
    long_post = "word " * 80 + "[1]"
    d = Draft("thread", "t", long_post, [long_post], method="llm")
    msgs = [p["msg"] for p in check(d, pack(), {"posts": [3, 5], "max_chars": 300})]
    assert any("over 300" in m for m in msgs) and any("1 posts" in m for m in msgs)
    short = Draft("blog", "t", "Too short [1]", method="llm")
    assert any(p["check"] == "length" for p in check(short, pack(), {"words": [600, 900]}))
    assert not any(p["check"] == "length" for p in check(short, pack(), {"words": [600, 900]},
                                                         enforce_minimums=False))


# ----------------------------------------------------------------- generate --

def test_llm_draft_ok():
    from trending_agent.content.generate import make_draft
    llm = FakeLLM([GOOD_THREAD])
    d, probs = make_draft(pack(), "thread", load_content_config(), llm)
    assert d.method == "llm" and d.model == "fake:1b" and len(d.parts) == 3 and not has_errors(probs)
    assert "[1] Grizzlies" in llm.prompts[0] and "TASK (thread)" in llm.prompts[0]


def test_llm_repair_pass():
    from trending_agent.content.generate import make_draft
    bad = {**GOOD_THREAD, "posts": ["It hit 5000 mentions. [1]", *GOOD_THREAD["posts"][1:]]}
    llm = FakeLLM([bad, GOOD_THREAD])
    d, probs = make_draft(pack(), "thread", load_content_config(), llm)
    assert not has_errors(probs) and len(llm.prompts) == 2 and "numbers not in the facts: 5000" in llm.prompts[1]


def test_llm_failure_falls_back():
    from trending_agent.content.generate import make_draft
    from trending_agent.intelligence.llm_client import LLMError
    for fmt in ("thread", "blog", "youtube", "short", "newsletter"):
        d, probs = make_draft(pack(), fmt, load_content_config(), FakeLLM([LLMError("down")]))
        assert d.method == "fallback" and d.body and not has_errors(probs), (fmt, probs)


def test_youtube_json_shape():
    from trending_agent.content.formats import from_json
    d = from_json("youtube", {"titles": ["A", "B"], "outline": ["x", "y"], "script": "Hello [1]"})
    assert d.parts == ["A", "B"] and "## Script" in d.body and d.title == "A"


# ------------------------------------------------------------- store/files --

def test_store_roundtrip_and_file_edits(db, fake_evidence):
    from trending_agent.content.pipeline import run_content
    from trending_agent.content.store import ContentError, get_item, set_status
    seed(db, trend())
    run = run_content(db, day=DAY, now=NOW, llm=FakeLLM([GOOD_THREAD]), formats=["thread"])
    item = run.made[0]
    assert item.status == "draft" and item.id == "2026-11-28-nba-cup-thread"
    text = open(item.path, encoding="utf-8").read()
    assert "## Sources" in text and "Notes for you" in text and "[1]" in text
    # hand edit that invents a number -> approve refuses, then --force works
    open(item.path, "w", encoding="utf-8").write(text.replace("36 mentions", "4000 mentions"))
    with pytest.raises(ContentError, match="4000"):
        set_status(db, item.id, "approved")
    assert get_item(db, item.id).status == "needs_fix" and get_item(db, item.id).method == "edited"
    assert set_status(db, item.id, "approved", force=True).status == "approved"


def test_parse_file_thread():
    from trending_agent.content.store import parse_file
    title, body, parts = parse_file("---\nid: x\n---\n\n# My title\n\n<!-- hint -->\n\nOne [1]\n\n---\n\nTwo\n\n"
                                    "## Sources\n\n1. x", "thread")
    assert title == "My title" and parts == ["One [1]", "Two"]


# ----------------------------------------------------------------- pipeline --

def test_pipeline_selection_and_reasons(db, fake_evidence):
    from trending_agent.content.pipeline import run_content
    seed(db, trend(), trend("Old Story", outlook="cooling"), trend("Tiny", score=20),
         trend("Early Bird", provisional=True), trend("Plane Crash Probe"))
    run = run_content(db, day=DAY, now=NOW, llm=False)
    assert {i.label for i in run.made} == {"NBA Cup"}
    reasons = dict(run.skipped)
    assert "outlook cooling" in reasons["Old Story"] and "score 20" in reasons["Tiny"]
    assert "day-one" in reasons["Early Bird"] and "blocked topic: crash" in reasons["Plane Crash Probe"]
    assert [i.format for i in run.made] == ["thread", "blog"]            # news angle -> thread, blog
    again = run_content(db, day=DAY, now=NOW, llm=False)
    assert not again.made and len(again.kept) == 2                       # same day: kept, not redone
    nxt = run_content(db, day=DAY + timedelta(days=1), now=NOW + timedelta(days=1), llm=False)
    assert "had content" in dict(nxt.skipped)["NBA Cup"]                 # cooldown


def test_pipeline_dry_run_and_explicit_trend(db, fake_evidence):
    from trending_agent.content.pipeline import run_content
    seed(db, trend("Old Story", outlook="cooling"))
    dry = run_content(db, day=DAY, now=NOW, dry_run=True, trend_id="old story")
    assert dry.planned == [("Old Story", ["thread", "blog"])] and not dry.made
    run = run_content(db, day=DAY, now=NOW, llm=False, trend_id="Old Story", formats=["newsletter"])
    assert [i.format for i in run.made] == ["newsletter"]


def test_pipeline_flags_repeats(db, fake_evidence):
    from trending_agent.content.pipeline import run_content
    cfg = load_content_config({"cooldown_days": 0})
    seed(db, trend())
    first = run_content(db, day=DAY, now=NOW, llm=False, formats=["thread"], cfg=cfg).made[0]
    assert first.status == "draft"
    db.execute("INSERT INTO briefings SELECT day + 1, trend_id, method, analysis, created_at FROM briefings")
    nxt = run_content(db, day=DAY + timedelta(days=1), now=NOW + timedelta(hours=2), llm=False, formats=["thread"],
                      cfg=cfg).made[0]
    assert nxt.status == "needs_fix" and any(c["check"] == "repeat" and first.id in c["msg"] for c in nxt.checks)


def test_report_gets_drafts_section(db, fake_evidence, settings):
    from trending_agent.content.pipeline import run_content
    settings.paths.reports_dir.mkdir(parents=True, exist_ok=True)
    md = settings.paths.reports_dir / "2026-11-28.md"
    md.write_text("# Report\n\n## Watchlist movers\n\nx\n", encoding="utf-8")
    seed(db, trend())
    run_content(db, day=DAY, now=NOW, llm=False)
    text = md.read_text(encoding="utf-8")
    assert "## Drafts ready" in text and text.index("Drafts ready") < text.index("Watchlist movers")
    run_content(db, day=DAY, now=NOW, llm=False, force=True)
    assert md.read_text(encoding="utf-8").count("## Drafts ready") == 1


# ----------------------------------------------------------------- publish --

def _approved(db, fake_evidence, fmt="thread", llm=None):
    from trending_agent.content.pipeline import run_content
    from trending_agent.content.store import set_status
    seed(db, trend())
    run = run_content(db, day=DAY, now=NOW, llm=llm or FakeLLM([GOOD_THREAD]), formats=[fmt])
    return set_status(db, run.made[0].id, "approved", force=True)


def _cfg(**on):
    return load_content_config({"publish": {ch: {"enabled": True} for ch in on}})


def test_bluesky_thread(db, fake_evidence, env, router):
    from trending_agent.content.publish import publish_item
    env(BLUESKY_HANDLE="me.bsky.social", BLUESKY_APP_PASSWORD="pw")
    item = _approved(db, fake_evidence)
    records = []
    router.add(r"createSession", json={"accessJwt": "jwt", "did": "did:plc:me"})

    def create(req):
        body = json.loads(req.content)
        records.append(body["record"])
        n = len(records)
        return httpx.Response(200, json={"uri": f"at://did:plc:me/app.bsky.feed.post/r{n}", "cid": f"c{n}"})
    router.add(r"createRecord", handler=create)
    res = publish_item(db, item.id, channels=["bluesky"], client=router.client, cfg=_cfg(bluesky=1))
    assert res[0].status == "posted" and res[0].url == "https://bsky.app/profile/me.bsky.social/post/r1"
    assert len(records) == 3 and "reply" not in records[0]
    assert records[2]["reply"]["root"]["uri"].endswith("/r1") and records[2]["reply"]["parent"]["uri"].endswith("/r2")
    f = records[0]["facets"][0]
    text_bytes = records[0]["text"].encode("utf-8")
    assert text_bytes[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode() == "↗espn.com"
    assert f["features"][0]["uri"] == "https://espn.com/a"
    assert any(x["features"][0].get("tag") == "NBACup" for x in records[2]["facets"])
    from trending_agent.content.store import get_item
    after = get_item(db, item.id)
    assert after.status == "published" and "bluesky" in after.publish_refs
    rv = db.query("SELECT acted_on, notes FROM reviews WHERE trend_id = 'nba cup'")
    assert rv[0]["acted_on"] == "y" and "bsky.app" in rv[0]["notes"]
    again = publish_item(db, item.id, channels=["bluesky"], client=router.client, cfg=_cfg(bluesky=1))
    assert again[0].status == "skipped" and again[0].detail == "already posted" and len(records) == 3


def test_bluesky_partial_thread_not_resent(db, fake_evidence, env, router):
    from trending_agent.content.publish import publish_item
    env(BLUESKY_HANDLE="me", BLUESKY_APP_PASSWORD="pw")
    item = _approved(db, fake_evidence)
    router.add(r"createSession", json={"accessJwt": "jwt", "did": "did:plc:me"})
    calls = {"n": 0}

    def create(req):
        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"uri": "at://x/app.bsky.feed.post/r1", "cid": "c"})
    router.add(r"createRecord", handler=create)
    res = publish_item(db, item.id, channels=["bluesky"], client=router.client, cfg=_cfg(bluesky=1))
    assert res[0].status == "partial"
    res2 = publish_item(db, item.id, channels=["bluesky"], client=router.client, cfg=_cfg(bluesky=1))
    assert res2[0].status == "skipped" and calls["n"] == 2


def test_mastodon_thread(db, fake_evidence, env, router):
    from trending_agent.content.publish import publish_item
    env(MASTODON_URL="https://masto.example", MASTODON_TOKEN="tok")
    item = _approved(db, fake_evidence)
    seen = []

    def status(req):
        seen.append((dict(req.headers), dict(httpx.QueryParams(req.content.decode()))))
        n = len(seen)
        return httpx.Response(200, json={"id": str(n), "url": f"https://masto.example/@me/{n}"})
    router.add(r"api/v1/statuses", handler=status)
    res = publish_item(db, item.id, channels=["mastodon"], client=router.client, cfg=_cfg(mastodon=1))
    assert res[0].status == "posted" and res[0].url == "https://masto.example/@me/1"
    assert seen[0][0]["idempotency-key"] == f"{item.id}-0" and seen[1][1]["in_reply_to_id"] == "1"
    assert "https://espn.com/a" in seen[0][1]["status"] and "#NBACup" in seen[2][1]["status"]


def test_wordpress_and_discord(db, fake_evidence, env, router):
    from trending_agent.content.publish import publish_item
    from trending_agent.content.store import set_status
    env(WP_URL="https://blog.example", WP_USER="me", WP_APP_PASSWORD="app pw",
        DISCORD_WEBHOOK_URL="https://discord.example/api/webhooks/1/x")
    blog = {"title": "NBA Cup explained", "body": "The NBA Cup is back [1].\n\n## Why now\n\n- **Standings** moved [2]"}
    item = _approved(db, fake_evidence, fmt="blog", llm=FakeLLM([blog, blog]))
    got = {}

    def wp(req):
        got["wp"] = (req.headers.get("authorization", ""), json.loads(req.content))
        return httpx.Response(201, json={"id": 77, "link": "https://blog.example/?p=77"})
    router.add(r"wp-json/wp/v2/posts", handler=wp)
    res = publish_item(db, item.id, client=router.client, cfg=_cfg(wordpress=1))
    assert res[0].status == "posted" and res[0].url.endswith("p=77")
    assert got["wp"][0].startswith("Basic ") and got["wp"][1]["status"] == "draft"
    assert '<a href="https://espn.com/a">espn.com</a>' in got["wp"][1]["content"] and "<h3>Why now</h3>" in \
        got["wp"][1]["content"] and "<strong>Standings</strong>" in got["wp"][1]["content"]

    from trending_agent.content.pipeline import run_content
    nl = run_content(db, day=DAY, now=NOW, llm=FakeLLM([{"title": "NBA Cup", "body": "Games ran Friday [1]. "
                                                                                       "Why it matters: fans."}]),
                     trend_id="nba cup", formats=["newsletter"]).made[0]
    set_status(db, nl.id, "approved", force=True)

    def hook(req):
        got["discord"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "999"})
    router.add(r"discord\.example", handler=hook)
    res = publish_item(db, nl.id, client=router.client, cfg=_cfg(discord=1))
    assert res[0].status == "posted" and got["discord"]["content"].startswith("**NBA Cup**")
    assert got["discord"]["allowed_mentions"] == {"parse": []}


def test_publish_guards(db, fake_evidence, env, router):
    from trending_agent.content.pipeline import run_content
    from trending_agent.content.publish import publish_item
    from trending_agent.content.store import ContentError
    seed(db, trend())
    item = run_content(db, day=DAY, now=NOW, llm=FakeLLM([GOOD_THREAD]), formats=["thread"]).made[0]
    with pytest.raises(ContentError, match="approve it first"):
        publish_item(db, item.id, client=router.client, cfg=_cfg(bluesky=1))
    preview = publish_item(db, item.id, dry_run=True, client=router.client)
    assert {r.channel for r in preview} == {"bluesky", "mastodon"} and all(r.status == "preview" for r in preview)
    assert not router.calls
    from trending_agent.content.store import set_status
    set_status(db, item.id, "approved")
    res = publish_item(db, item.id, client=router.client, cfg=_cfg())                 # channels off
    assert all(r.status == "skipped" and "off" in r.detail for r in res)
    res = publish_item(db, item.id, client=router.client, cfg=_cfg(bluesky=1, mastodon=1))  # no keys
    assert all("missing" in r.detail for r in res) and not router.calls
    yt = run_content(db, day=DAY, now=NOW, llm=False, trend_id="nba cup", formats=["youtube"]).made[0]
    set_status(db, yt.id, "approved", force=True)
    with pytest.raises(ContentError, match="no channels"):
        publish_item(db, yt.id, client=router.client)


def test_fill_in_blocks_publish(db, fake_evidence, env, router):
    from trending_agent.content.pipeline import run_content
    from trending_agent.content.publish import publish_item
    from trending_agent.content.store import ContentError, set_status
    env(WP_URL="https://blog.example", WP_USER="me", WP_APP_PASSWORD="pw")
    seed(db, trend())
    item = run_content(db, day=DAY, now=NOW, llm=False, formats=["blog"]).made[0]
    set_status(db, item.id, "approved")
    with pytest.raises(ContentError, match="FILL IN"):
        publish_item(db, item.id, client=router.client, cfg=_cfg(wordpress=1))


def test_md_to_html():
    from trending_agent.content.publish import md_to_html
    h = md_to_html("Intro with [x](https://a.example) and *it*.\n\n## Head\n\n- one\n- **two**\n\nEnd <b>")
    assert h == ('<p>Intro with <a href="https://a.example">x</a> and <em>it</em>.</p>\n<h3>Head</h3>\n'
                 '<ul><li>one</li><li><strong>two</strong></li></ul>\n<p>End &lt;b&gt;</p>')


def test_render_markdown_links():
    assert render_markdown("Hi [1] there [9].", {1: "https://www.espn.com/x"}) == \
        "Hi ([espn.com](https://www.espn.com/x)) there."


# ----------------------------------------------------------------- metrics --

def test_metrics_and_performance(db, fake_evidence, env, router):
    from trending_agent.content.metrics import content_stats, fetch_metrics, performance
    from trending_agent.content.store import get_item, save_item
    env(MASTODON_URL="https://masto.example", MASTODON_TOKEN="tok")
    item = _approved(db, fake_evidence)
    item.status = "published"
    item.publish_refs = {"bluesky": {"url": "u", "ref": "at://a/app.bsky.feed.post/1,at://a/app.bsky.feed.post/2"},
                         "mastodon": {"url": "m", "ref": "11,12"}}
    save_item(db, item, write=False)
    router.add(r"public\.api\.bsky\.app", json={"posts": [{"likeCount": 5, "repostCount": 1, "replyCount": 2},
                                                          {"likeCount": 1}]})
    router.add(r"masto\.example/api/v1/statuses/1[12]", json={"favourites_count": 3, "reblogs_count": 1,
                                                             "replies_count": 0})
    monkey_today = date.today()
    item.day = monkey_today
    save_item(db, item, write=False)
    assert fetch_metrics(db, client=router.client) == 1
    m = get_item(db, item.id).metrics
    assert m["bluesky"]["likes"] == 6 and m["bluesky"]["replies"] == 2 and m["mastodon"]["likes"] == 6
    rows = content_stats(db)
    assert rows[0].published == 1 and rows[0].measured == 1 and rows[0].avg_engagement == 6 + 6 + 2 * (1 + 2 + 2)
    assert performance(db, angle="news") == {}                       # fewer than 3 measured posts


def test_choose_formats_prefers_performance(db, monkeypatch):
    from trending_agent.content.pipeline import choose_formats
    monkeypatch.setattr("trending_agent.content.metrics.performance",
                        lambda db, angle=None, days=90: {"blog": {"n": 3, "score": 40}, "thread": {"n": 3, "score": 5}})
    cfg = load_content_config()
    assert choose_formats(db, cfg, pack()) == ["blog", "thread"]
    cfg.prefer_performance = False
    assert choose_formats(db, cfg, pack()) == ["thread", "blog"]


# --------------------------------------------------------------------- api --

def test_content_api(db, fake_evidence, settings, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from trending_agent.output.api import create_app
    monkeypatch.setattr("trending_agent.output.api.get_settings", lambda: settings)
    seed(db, trend())
    c = TestClient(create_app(db), base_url="http://127.0.0.1:8000")
    assert "Content" in c.get("/content").text
    made = c.post("/api/content/make", json={"llm": False, "trend_id": "nba cup", "formats": ["thread"]}).json()
    iid = made["made"][0]
    assert c.get("/api/content").json()[0]["id"] == iid
    one = c.get(f"/api/content/{iid}").json()
    assert set(one["previews"]) == {"bluesky", "mastodon"}
    bad = c.put(f"/api/content/{iid}", json={"body": "Now 12345 fans [1]"}).json()
    assert bad["status"] == "needs_fix"
    assert c.post(f"/api/content/{iid}/status", json={"status": "approved"}).status_code == 400
    assert c.post(f"/api/content/{iid}/status", json={"status": "published"}).status_code == 400
    ok = c.put(f"/api/content/{iid}", json={"body": "NBA Cup is back [1]\n\n---\n\nWatch the quarterfinals [2]"}).json()
    assert ok["status"] == "draft" and ok["parts"] == ["NBA Cup is back [1]", "Watch the quarterfinals [2]"]
    assert c.post(f"/api/content/{iid}/status", json={"status": "approved"}).json()["status"] == "approved"


def test_cli_content_smoke(db, fake_evidence, monkeypatch):
    from typer.testing import CliRunner

    from trending_agent.cli import app
    seed(db, trend())
    monkeypatch.setattr("trending_agent.storage.db.get_db", lambda: db)

    class _FrozenNow(datetime):                # the CLI uses the real clock; pin it to the test's NOW
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)
    monkeypatch.setattr("trending_agent.content.pipeline.datetime", _FrozenNow)
    r = CliRunner().invoke(app, ["content", "make", "--no-llm", "--format", "thread"])
    assert r.exit_code == 0, r.output
    assert "nba-cup-thread" in CliRunner().invoke(app, ["content", "list"]).output
    assert CliRunner().invoke(app, ["content", "make", "--format", "poem"]).exit_code != 0
