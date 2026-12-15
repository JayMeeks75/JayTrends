"""
trending_agent/collectors/hackernews.py

Hacker News Firebase API (no key, no published rate limit; be polite).

    - id: hackernews_top
      type: hackernews
      schedule: "every 15m"
      rate_limit: { per_second: 10 }
      params:
        lists: [topstories, newstories]   # topstories | newstories | beststories | askstories | showstories
        limit: 100                        # items per list
        min_score: 0
        workers: 8
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

API = "https://hacker-news.firebaseio.com/v0"
LISTS = {"topstories", "newstories", "beststories", "askstories", "showstories"}


@register("hackernews")
class HackerNewsCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        p = self.params
        lists = p.get("lists", ["topstories"])
        bad = set(lists) - LISTS
        if bad:
            raise ValueError(f"unknown lists {sorted(bad)}; use {sorted(LISTS)}")
        limit = int(p.get("limit", 100))

        ids: list[int] = []
        rank: dict[int, int] = {}
        for name in lists:
            for i, item_id in enumerate(self.get_json(f"{API}/{name}.json")[:limit], start=1):
                if item_id not in rank:
                    ids.append(item_id)
                    rank[item_id] = i if name == "topstories" else rank.get(item_id, 0)

        with ThreadPoolExecutor(max_workers=int(p.get("workers", 8))) as pool:
            items = list(pool.map(self._item, ids))

        min_score = float(p.get("min_score", 0))
        out = []
        for d in items:
            if not d or d.get("dead") or d.get("deleted") or d.get("type") not in ("story", "job", "poll"):
                continue
            if d.get("score", 0) < min_score:
                continue
            out.append(self.signal(
                native_id=str(d["id"]),
                url=d.get("url") or f"https://news.ycombinator.com/item?id={d['id']}",
                title=d.get("title", ""),
                text=d.get("text", ""),
                published_at=datetime.fromtimestamp(d["time"], tz=UTC) if d.get("time") else None,
                lang="en",
                metrics={"score": d.get("score", 0), "comments": d.get("descendants", 0),
                         "rank": rank.get(d["id"], 0)},
            ))
        return out

    def _item(self, item_id: int) -> dict[str, Any] | None:
        try:
            return self.get_json(f"{API}/item/{item_id}.json")
        except Exception as e:  # noqa: BLE001 - logged and reported
            self.log.debug("item %s failed: %s", item_id, e)
            return None
