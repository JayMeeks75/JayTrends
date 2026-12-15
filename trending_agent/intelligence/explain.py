"""
trending_agent/intelligence/explain.py

Evidence for a trend: the best example items and a plain-language "why it's flagged".

    from trending_agent.intelligence.explain import evidence, why
    items = evidence(db, trend, limit=5)      # list[Evidence], best first, one per source first
    print(why(db, trend))                     # "38 mentions yesterday vs a normal 4/day (z 9.1) in news, social ..."

Items come from the trend's terms over the last 48 hours: first the sample items
stored with the term counts, then (if there are few) items whose title contains the
trend's label. They're ranked by engagement within their source, recency and source
variety, so the list isn't five copies of the same outlet.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

ENGAGEMENT_KEYS = ("views", "score", "points", "stars", "likes", "posts", "upvotes", "comments", "downloads")


@dataclass
class Evidence:
    id: str
    source: str
    category: str
    title: str
    url: str
    published_at: datetime | None
    region: str = "global"
    metrics: dict[str, float] = field(default_factory=dict)
    rank_score: float = 0.0

    @property
    def sentiment(self) -> float | None:
        return self.metrics.get("sentiment")


def _loads(v: Any, default: Any) -> Any:
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _engagement(m: dict) -> float:
    for k in ENGAGEMENT_KEYS:
        v = m.get(k)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return 0.0


def evidence(db: Database, trend: Trend | dict, limit: int = 5, hours: int = 48,
             now: datetime | None = None) -> list[Evidence]:
    t = trend if isinstance(trend, Trend) else Trend(**{**trend, "terms": _loads(trend.get("terms"), []),
                                                       "categories": _loads(trend.get("categories"), []),
                                                       "sources": _loads(trend.get("sources"), []),
                                                       "regions": _loads(trend.get("regions"), []),
                                                       "evidence_urls": _loads(trend.get("evidence_urls"), [])})
    now = now or datetime.now(UTC)
    since = now - timedelta(hours=hours)
    terms = t.terms or [t.trend_id]
    ids: list[str] = []
    for r in db.query("SELECT sample_signal_ids FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? "
                      "AND list_contains(?, term_id) ORDER BY bucket_start DESC", [since, terms]):
        for sid in _loads(r["sample_signal_ids"], []):
            if sid not in ids:
                ids.append(sid)
    rows = db.query("SELECT id, source, category, title, url, published_at, fetched_at, region, metrics FROM signals "
                    "WHERE list_contains(?, id)", [ids[:300]]) if ids else []
    if len(rows) < limit and t.label and len(t.label) >= 3:
        have = {r["id"] for r in rows}
        extra = db.query("SELECT id, source, category, title, url, published_at, fetched_at, region, metrics FROM signals "
                         "WHERE fetched_at >= ? AND title ILIKE ? ORDER BY fetched_at DESC LIMIT 50",
                         [since, f"%{t.label}%"])
        rows += [r for r in extra if r["id"] not in have]

    by_source: dict[str, list[float]] = {}
    items: list[Evidence] = []
    for r in rows:
        m = _loads(r["metrics"], {})
        by_source.setdefault(r["source"], []).append(_engagement(m))
        items.append(Evidence(r["id"], r["source"], r["category"], r["title"] or "", r["url"] or "",
                              r["published_at"] or r["fetched_at"], r["region"] or "global", m))
    for e in items:
        peers = sorted(by_source.get(e.source, [0.0]))
        eng = _engagement(e.metrics)
        pct = sum(1 for p in peers if p <= eng) / len(peers) if eng else 0.3
        age_h = max((now - e.published_at).total_seconds() / 3600, 0) if e.published_at else hours
        e.rank_score = round(0.6 * pct + 0.4 * max(0.0, 1 - age_h / hours) + (0.1 if e.title else -0.5), 4)

    items.sort(key=lambda e: -e.rank_score)
    picked: list[Evidence] = []
    seen_src: set[str] = set()
    seen_title: set[str] = set()
    for pass_ in (0, 1):                                  # one per source first, then fill
        for e in items:
            key = e.title.lower()[:80]
            if len(picked) >= limit or e in picked or (key and key in seen_title):
                continue
            if pass_ == 0 and e.source in seen_src:
                continue
            picked.append(e)
            seen_src.add(e.source)
            if key:
                seen_title.add(key)
    return picked


def why(db: Database, trend: Trend, now: datetime | None = None) -> str:
    """One line of plain numbers behind the flag."""
    from trending_agent.detection.timeseries import load_series
    now = now or datetime.now(UTC)
    series = load_series(db, trend.trend_id, "1d", buckets=30, end=now)
    hist = sorted(series[:-2]) or [0]
    normal = hist[len(hist) // 2]
    recent = max(series[-2], series[-1])
    age = (now - trend.first_seen).days if trend.first_seen else 0
    sig = trend.signals or {}
    if trend.provisional and sig.get("expected_24h") is not None:
        parts = [f"{sig.get('observed_24h', recent):.0f} mentions in 24 h vs ~{sig['expected_24h']:.1f} expected from "
                 f"comparable sources ({sig.get('lift', 0):.0f}x, z {trend.max_z:.1f}, day-one baseline)"]
    else:
        parts = [f"{recent:.0f} mentions/day vs a normal {normal:.0f}/day (z {trend.max_z:.1f})"]
    if trend.categories:
        parts.append(f"in {', '.join(trend.categories)}")
    if trend.sources:
        parts.append(f"{len(trend.sources)} sources")
    parts.append("first seen today" if age < 1 else f"first seen {age} day{'s' if age != 1 else ''} ago")
    return "; ".join(parts)
