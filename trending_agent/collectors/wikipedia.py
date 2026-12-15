"""
trending_agent/collectors/wikipedia.py

Wikipedia pageviews (Wikimedia REST API, no key; send a contact email in the
User-Agent via CONTACT_EMAIL).

Daily "top articles" per project. Wikimedia publishes a day's totals a few
hours after midnight UTC, so the collector asks for yesterday and falls back
to the day before if it isn't out yet.

    - id: wikipedia_top
      type: wikipedia
      schedule: "daily 06:00"
      rate_limit: { per_second: 20 }
      params:
        projects: [en.wikipedia, de.wikipedia, es.wikipedia, fr.wikipedia, ja.wikipedia]
        top_n: 200

Also used by backfill:  WikipediaCollector.article_views(project, title, start, end)

The real-time EventStreams feed (edits) is a streaming source and is added with
the Bluesky firehose in Week 3; this pass-based collector covers pageviews.
"""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import httpx

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

API = "https://wikimedia.org/api/rest_v1/metrics/pageviews"

# Pages that are always on top and say nothing about trends
SKIP = re.compile(
    r"^(Main_Page|Special:|Wikipedia:|Portal:|File:|Help:|Talk:|User:|Template:|Category:|"
    r"Hauptseite|Spezial:|Wikipédia:Accueil|Spécial:|Especial:|Wikipedia:Portada|"
    r"メインページ|特別:|-$|Undefined$)",
    re.IGNORECASE,
)

LANG_REGION = {"en": "global", "de": "DE", "es": "global", "fr": "FR", "ja": "JP",
               "it": "IT", "pt": "global", "ru": "RU", "zh": "CN", "ko": "KR", "nl": "NL", "pl": "PL"}


def _title(article: str) -> str:
    return article.replace("_", " ")


@register("wikipedia")
class WikipediaCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        projects = self.params.get("projects", ["en.wikipedia"])
        top_n = int(self.params.get("top_n", 200))
        out: list[Signal] = []
        for project in projects:
            day, articles = self._top(project)
            if day is None:
                self.log.warning("%s: no pageview data for the last 3 days", project)
                continue
            out.extend(self._signals(project, day, articles[:top_n]))
        return out

    def _top(self, project: str) -> tuple[date | None, list[dict]]:
        today = datetime.now(UTC).date()
        for back in (1, 2, 3):
            d = today - timedelta(days=back)
            url = f"{API}/top/{project}/all-access/{d:%Y/%m/%d}"
            try:
                data = self.get_json(url)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue
                raise
            items = data.get("items") or []
            if items:
                return d, items[0].get("articles", [])
        return None, []

    def top_on(self, project: str, day: date) -> list[dict]:
        """Top articles for one specific day (for backfill); [] if Wikimedia has no data for it."""
        try:
            data = self.get_json(f"{API}/top/{project}/all-access/{day:%Y/%m/%d}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return []
            raise
        items = data.get("items") or []
        return items[0].get("articles", []) if items else []

    def _signals(self, project: str, day: date, articles: list[dict]) -> list[Signal]:
        lang = project.split(".")[0]
        region = LANG_REGION.get(lang, "global")
        stamp = datetime(day.year, day.month, day.day, tzinfo=UTC)
        out = []
        rank = 0
        for a in articles:
            name = a.get("article", "")
            if not name or SKIP.search(name):
                continue
            rank += 1
            out.append(self.signal(
                native_id=f"{project}:{name}:{day.isoformat()}",  # new id each day
                url=f"https://{project}.org/wiki/{quote(name)}",
                title=_title(name),
                published_at=stamp,
                lang=lang,
                region=region,
                metrics={"views": a.get("views", 0), "rank": rank},
            ))
        return out

    def article_views(self, project: str, title: str, start: date, end: date) -> list[tuple[date, int]]:
        """Daily user views for one article (for backfill)."""
        name = quote(title.replace(" ", "_"), safe="")
        url = f"{API}/per-article/{project}/all-access/user/{name}/daily/{start:%Y%m%d}00/{end:%Y%m%d}00"
        try:
            data = self.get_json(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return []
            raise
        return [(datetime.strptime(i["timestamp"][:8], "%Y%m%d").date(), int(i["views"]))
                for i in data.get("items", [])]
