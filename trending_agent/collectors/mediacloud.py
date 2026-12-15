"""
trending_agent/collectors/mediacloud.py

Media Cloud news search (replaces the GDELT DOC "watch" search). Free key from search.mediacloud.org,
put it in .env as MC_API_KEY.

    - id: mediacloud_watch
      type: mediacloud
      auth_env: [MC_API_KEY]
      schedule: "every 1h"
      params:
        queries: ['"artificial intelligence"', 'tariffs']
        collection_ids: [34412234]   # 34412234 = United States - National
        days: 1                      # how far back to look (Media Cloud works in whole days)
        max_records: 100             # per query
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

US_NATIONAL = 34412234


def _when(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=UTC)
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


@register("mediacloud")
class MediaCloudCollector(BaseCollector):
    api_factory = None  # tests can inject a fake SearchApi class

    def _api(self):
        key = self.key("MC_API_KEY")
        if self.api_factory is not None:
            return self.api_factory(key)
        import mediacloud.api
        return mediacloud.api.SearchApi(key)

    def fetch(self) -> list[Signal]:
        p = self.params
        queries = p.get("queries") or []
        if not queries:
            raise ValueError("mediacloud needs params.queries")
        collections = [int(c) for c in (p.get("collection_ids") or [US_NATIONAL])]
        max_records = int(p.get("max_records", 100))
        end = datetime.now(UTC).date()
        start = end - timedelta(days=int(p.get("days", 1)))
        api = self._api()
        out: list[Signal] = []
        for q in queries:
            got, token = 0, None
            while got < max_records:
                self.limiter.acquire()
                self.requests += 1
                stories, token = api.story_list(q, start, end, collection_ids=collections,
                                                pagination_token=token)
                for s in stories:
                    out.append(self.signal(
                        native_id=str(s.get("id") or s.get("url", "")),
                        url=s.get("url", ""),
                        title=s.get("title", ""),
                        text=f"Query: {q}",
                        published_at=_when(s.get("publish_date")),
                        lang=(s.get("language") or "und")[:2].lower(),
                        region=p.get("region", "US"),
                    ))
                    got += 1
                    if got >= max_records:
                        break
                if not token or not stories:
                    break
        return out
