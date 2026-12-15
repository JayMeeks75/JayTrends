"""
trending_agent/collectors/apple_charts.py

Apple Marketing Tools RSS charts (no key): App Store, Apple Music, Podcasts, Books.

    - id: apple_charts
      type: apple_charts
      title_is_term: true
      dedupe: id
      schedule: "daily 09:30"
      params:
        countries: [us, gb]
        limit: 50
        charts:                      # media / chart / type, as in the feed URL
          - apps/top-free/apps
          - apps/top-paid/apps
          - music/most-played/songs
          - podcasts/top/podcasts
          - books/top-free/books

URL: https://rss.applemarketingtools.com/api/v2/<country>/<media>/<chart>/<limit>/<type>.json
One signal per item per chart per day. Title = app / song / show name; text = artist
or developer and genres, so artists and genres get counted too.
"""
from __future__ import annotations

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

API = "https://rss.applemarketingtools.com/api/v2/{country}/{media}/{chart}/{limit}/{type}.json"
DEFAULT_CHARTS = ["apps/top-free/apps", "music/most-played/songs", "podcasts/top/podcasts"]


@register("apple_charts")
class AppleChartsCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        countries = self.params.get("countries", ["us"])
        limit = max(10, min(100, int(self.params.get("limit", 50))))
        out: list[Signal] = []
        errors = []
        for country in countries:
            for chart in self.params.get("charts", DEFAULT_CHARTS):
                try:
                    media, name, typ = chart.split("/")
                except ValueError:
                    raise ValueError(f"chart '{chart}' must look like media/chart/type, e.g. apps/top-free/apps") from None
                url = API.format(country=country, media=media, chart=name, limit=limit, type=typ)
                try:
                    feed = (self.get_json(url) or {}).get("feed") or {}
                except Exception as e:  # noqa: BLE001 - one chart failing must not stop the rest
                    code = getattr(getattr(e, "response", None), "status_code", None)
                    errors.append(f"{country} {chart}: " + (f"HTTP {code}" if code else str(e)))
                    continue
                out.extend(self.to_signals(feed, country, chart))
        if errors and not out:
            raise RuntimeError("; ".join(errors[:3]))
        for e in errors:
            self.log.warning("chart failed: %s", e)
        return out

    def to_signals(self, feed: dict, country: str, chart: str) -> list[Signal]:
        out = []
        region = country.upper() if country.lower() != "gb" else "GB"
        for rank, it in enumerate(feed.get("results") or [], start=1):
            if not it.get("name"):
                continue
            genres = [g.get("name") for g in it.get("genres") or [] if g.get("name") and g.get("name") != "Music"]
            text = " · ".join(p for p in (it.get("artistName") or "", ", ".join(genres)) if p)
            out.append(self.signal(
                native_id=f"{country}:{chart}:{it.get('id')}:{self.today()}",
                url=it.get("url") or "",
                title=it["name"],
                text=text,
                published_at=to_utc(it.get("releaseDate")),
                region=region,
                metrics={"rank": rank},
            ))
        return out
