"""
trending_agent/content/metrics.py

Engagement for published drafts, and what it says about formats and angles.

    fetch_metrics(db)              # likes / reposts / replies from Bluesky and Mastodon (last 14 days)
    content_stats(db, days=28)     # per format and angle: drafted, published, average engagement
    performance(db, angle="news")  # {format: {"n": 4, "score": 12.5}} once 3+ posts exist (format order)

Engagement = likes + 2 x (reposts + replies + quotes). WordPress and Discord have no free
counts, so those posts count as published but not in the averages.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx

from trending_agent.content.store import ContentItem, list_items, save_item
from trending_agent.core.config import secret
from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)
APPVIEW = "https://public.api.bsky.app/xrpc/app.bsky.feed.getPosts"
MIN_SAMPLES = 3


def engagement(m: dict[str, Any]) -> float:
    return float(m.get("likes", 0)) + 2 * (float(m.get("reposts", 0)) + float(m.get("replies", 0))
                                           + float(m.get("quotes", 0)))


def item_engagement(item: ContentItem) -> float | None:
    vals = [engagement(m) for m in (item.metrics or {}).values() if isinstance(m, dict)]
    return sum(vals) if vals else None


def _bluesky(ref: dict, client: httpx.Client) -> dict[str, Any] | None:
    uris = [u for u in (ref.get("ref") or "").split(",") if u.startswith("at://")][:25]
    if not uris:
        return None
    r = client.get(APPVIEW, params=[("uris", u) for u in uris])
    r.raise_for_status()
    posts = r.json().get("posts", [])
    return {"likes": sum(p.get("likeCount", 0) for p in posts), "reposts": sum(p.get("repostCount", 0) for p in posts),
            "replies": sum(p.get("replyCount", 0) for p in posts), "quotes": sum(p.get("quoteCount", 0) for p in posts)}


def _mastodon(ref: dict, client: httpx.Client) -> dict[str, Any] | None:
    ids = [i for i in (ref.get("ref") or "").split(",") if i][:25]
    base = secret("MASTODON_URL").rstrip("/")
    if not ids or not base:
        return None
    head = {"Authorization": f"Bearer {secret('MASTODON_TOKEN')}"} if secret("MASTODON_TOKEN") else {}
    tot = {"likes": 0, "reposts": 0, "replies": 0, "quotes": 0}
    for i in ids:
        r = client.get(f"{base}/api/v1/statuses/{i}", headers=head)
        r.raise_for_status()
        s = r.json()
        tot["likes"] += s.get("favourites_count", 0)
        tot["reposts"] += s.get("reblogs_count", 0)
        tot["replies"] += s.get("replies_count", 0)
    return tot


FETCHERS = {"bluesky": _bluesky, "mastodon": _mastodon}


def fetch_metrics(db: Database, days: int = 14, client: httpx.Client | None = None,
                  progress: bool = False) -> int:
    """Refresh counts for posts published in the last `days`. Returns items updated."""
    since = datetime.now(UTC).date() - timedelta(days=days)
    items = [i for i in list_items(db, status="published", since=since, limit=1000)
             if any(ch in FETCHERS for ch in i.publish_refs)]
    own = client is None
    client = client or httpx.Client(timeout=20, headers={"User-Agent": "trending-agent/0.3"})
    updated = 0
    bar = task = None
    if progress and items:
        from trending_agent.core.progress import make_progress
        bar = make_progress(transient=True)
        task = bar.add_task("Engagement", total=len(items))
        bar.start()
    try:
        for item in items:
            changed = False
            for ch, ref in item.publish_refs.items():
                fn = FETCHERS.get(ch)
                if not fn:
                    continue
                try:
                    m = fn(ref, client)
                except (httpx.HTTPError, ValueError, KeyError) as e:
                    log.info("metrics %s/%s failed: %s", item.id, ch, e)
                    continue
                if m is not None:
                    item.metrics[ch] = {**m, "fetched_at": datetime.now(UTC).isoformat()}
                    changed = True
            if changed:
                save_item(db, item, write=False)
                updated += 1
            if bar:
                bar.advance(task)
    finally:
        if bar:
            bar.stop()
        if own:
            client.close()
    return updated


@dataclass
class StatRow:
    format: str
    angle: str
    drafted: int = 0
    approved: int = 0
    published: int = 0
    rejected: int = 0
    measured: int = 0
    avg_engagement: float | None = None


def content_stats(db: Database, days: int = 28) -> list[StatRow]:
    rows: dict[tuple[str, str], StatRow] = {}
    scores: dict[tuple[str, str], list[float]] = {}
    for it in list_items(db, since=datetime.now(UTC).date() - timedelta(days=days), limit=5000):
        key = (it.format, it.angle or "?")
        r = rows.setdefault(key, StatRow(*key))
        r.drafted += 1
        if it.status == "approved":
            r.approved += 1
        elif it.status == "published":
            r.published += 1
            e = item_engagement(it)
            if e is not None:
                scores.setdefault(key, []).append(e)
        elif it.status == "rejected":
            r.rejected += 1
    for key, vals in scores.items():
        rows[key].measured = len(vals)
        rows[key].avg_engagement = round(sum(vals) / len(vals), 1)
    return sorted(rows.values(), key=lambda r: (r.angle, -(r.avg_engagement or -1), r.format))


def performance(db: Database, angle: str | None = None, days: int = 90) -> dict[str, dict[str, float]]:
    """{format: {n, score}} for an angle, only formats with MIN_SAMPLES+ measured posts."""
    out: dict[str, dict[str, float]] = {}
    try:
        stats = content_stats(db, days)
    except Exception:  # noqa: BLE001 - no table yet / old database: no performance data
        return out
    for r in stats:
        if angle and r.angle != angle:
            continue
        if r.measured >= MIN_SAMPLES and r.avg_engagement is not None:
            out[r.format] = {"n": r.measured, "score": r.avg_engagement}
    return out
