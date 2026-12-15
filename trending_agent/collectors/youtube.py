"""
trending_agent/collectors/youtube.py

YouTube Data API v3: most popular videos per region (free key, 10,000 quota units/day;
each call here costs 1 unit).

    - id: youtube_popular
      type: youtube
      schedule: "every 3h"
      auth_env: [YOUTUBE_API_KEY]
      params:
        regions: [US, GB, CA, IN]
        max_results: 50              # 1..50
        category_id: ""              # optional, e.g. "28" = Science & Technology

One signal per video per day (views change every run; the daily id keeps one
observation a day). Title, tags and the first lines of the description become text.
"""
from __future__ import annotations

from datetime import UTC, datetime

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

API = "https://www.googleapis.com/youtube/v3/videos"


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


@register("youtube")
class YouTubeCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        regions = self.params.get("regions") or [self.cfg.region if self.cfg.region != "global" else "US"]
        n = max(1, min(50, int(self.params.get("max_results", 50))))
        out: list[Signal] = []
        for region in regions:
            q = {"part": "snippet,statistics", "chart": "mostPopular", "regionCode": region,
                 "maxResults": n, "key": self.key("YOUTUBE_API_KEY")}
            if self.params.get("category_id"):
                q["videoCategoryId"] = str(self.params["category_id"])
            data = self.get_json(API, params=q)
            out.extend(self.to_signals(data.get("items", []), region))
        return out

    def to_signals(self, items: list[dict], region: str) -> list[Signal]:
        today = datetime.now(UTC).date().isoformat()
        out = []
        for rank, v in enumerate(items, start=1):
            sn, st = v.get("snippet") or {}, v.get("statistics") or {}
            if not v.get("id") or not sn.get("title"):
                continue
            tags = sn.get("tags") or []
            desc = "\n".join((sn.get("description") or "").splitlines()[:3])
            text = "\n".join(p for p in (desc, ("Tags: " + ", ".join(tags[:15])) if tags else "") if p)
            lang = (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "und").split("-")[0]
            out.append(self.signal(
                native_id=f"{region}:{v['id']}:{today}",
                url=f"https://www.youtube.com/watch?v={v['id']}",
                title=sn["title"],
                text=text,
                published_at=to_utc(sn.get("publishedAt")),
                region=region,
                lang=lang,
                metrics={"views": _int(st.get("viewCount")), "likes": _int(st.get("likeCount")),
                         "comments": _int(st.get("commentCount")), "rank": rank},
            ))
        return out
