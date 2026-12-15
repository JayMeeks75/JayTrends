"""
trending_agent/collectors/google_trends.py

Google Trends "Trending now" (public RSS feed, no key, no pytrends).

    - id: google_trends
      type: google_trends
      title_is_term: true            # the search query IS the topic
      dedupe: id                     # same query again tomorrow is a new observation
      schedule: "every 1h"
      params:
        geos: [US, GB, CA, AU, IN]
        max_news: 3                  # news headlines kept per trend (they become the text)

One signal per trending search per region per day. Later runs the same day update
nothing (same id), so a query counts once per region per day; a query trending in
5 regions counts 5 times. approx_traffic ("2000+", "50K+") is kept as metrics.views.
"""
from __future__ import annotations

import re
from defusedxml import ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

FEED = "https://trends.google.com/trending/rss?geo={geo}"
NS = {"ht": "https://trends.google.com/trending/rss"}
GEO_LANG = {"US": "en", "GB": "en", "CA": "en", "AU": "en", "IN": "en", "IE": "en", "NZ": "en",
            "DE": "de", "FR": "fr", "ES": "es", "MX": "es", "IT": "it", "BR": "pt", "JP": "ja", "KR": "ko"}


def parse_traffic(s: str | None) -> int:
    """'2000+' -> 2000, '50K+' -> 50000, '1M+' -> 1000000."""
    m = re.match(r"\s*([\d.,]+)\s*([KkMm]?)", s or "")
    if not m:
        return 0
    n = float(m.group(1).replace(",", ""))
    return int(n * {"k": 1_000, "m": 1_000_000}.get(m.group(2).lower(), 1))


def _date(s: str | None) -> datetime | None:
    try:
        return parsedate_to_datetime(s).astimezone(UTC) if s else None
    except (TypeError, ValueError):
        return None


@register("google_trends")
class GoogleTrendsCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        geos = self.params.get("geos") or [self.params.get("geo") or self.cfg.region or "US"]
        out: list[Signal] = []
        for geo in geos:
            out.extend(self.parse(self.get(FEED.format(geo=geo)).text, geo))
        return out

    def parse(self, xml: str, geo: str) -> list[Signal]:
        max_news = int(self.params.get("max_news", 3))
        root = ET.fromstring(xml)
        today = datetime.now(UTC).date().isoformat()
        out = []
        for rank, item in enumerate(root.iter("item"), start=1):
            query = (item.findtext("title") or "").strip()
            if not query:
                continue
            news = item.findall("ht:news_item", NS)[:max_news]
            titles = [n.findtext("ht:news_item_title", "", NS).strip() for n in news]
            urls = [n.findtext("ht:news_item_url", "", NS).strip() for n in news]
            out.append(self.signal(
                native_id=f"{geo}:{query.lower()}:{today}",
                url=next((u for u in urls if u), "")
                or f"https://trends.google.com/trends/explore?q={quote_plus(query)}&geo={geo}",
                title=query,
                text="\n".join(t for t in titles if t),
                published_at=_date(item.findtext("pubDate")),
                region=geo,
                lang=GEO_LANG.get(geo, "und"),
                metrics={"views": parse_traffic(item.findtext("ht:approx_traffic", "", NS)), "rank": rank},
            ))
        return out
