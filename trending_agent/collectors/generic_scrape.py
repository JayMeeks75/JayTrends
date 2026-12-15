"""
trending_agent/collectors/generic_scrape.py

CSS-selector scraper for public pages with no API. **Off by default** (tier SCRAPE):
check the site's terms and robots.txt before enabling one. robots.txt is always
checked and a disallowed page is never fetched.

    pip install -e ".[sources]"      # installs beautifulsoup4

    - id: github_trending_page
      type: scrape
      enabled: false
      tier: SCRAPE
      title_is_term: true
      dedupe: id
      schedule: "daily 10:00"
      rate_limit: { per_minute: 2 }
      url: https://github.com/trending
      params:
        item: "article.Box-row"              # one element per item
        title: "h2 a"                        # text of this element (inside the item)
        link: "h2 a@href"                    # attribute after @; relative links are resolved
        text: "p"                            # optional
        metrics: { stars: "span.d-inline-block.float-sm-right" }   # numbers parsed from the text
        max_items: 50
        id_per: day                          # ranked pages: one observation per day

Selectors are standard CSS (BeautifulSoup .select). "@attr" reads an attribute.
"""
from __future__ import annotations

import re
from functools import lru_cache
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

log = get_logger(__name__)

_NUM = re.compile(r"[\d][\d,.]*\s*[kKmM]?")


def _number(text: str) -> float | None:
    m = _NUM.search(text or "")
    if not m:
        return None
    s = m.group(0).replace(",", "").strip()
    mult = {"k": 1e3, "m": 1e6}.get(s[-1].lower(), 1) if s[-1].isalpha() else 1
    try:
        return float(s.rstrip("kKmM").strip()) * mult
    except ValueError:
        return None


class RobotsDisallowed(RuntimeError):
    pass


@register("scrape")
class ScrapeCollector(BaseCollector):
    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        text = _robots_cache(self, robots_url)
        rp = RobotFileParser()
        rp.parse(text.splitlines())
        return rp.can_fetch(self.settings.user_agent, url)

    def fetch(self) -> list[Signal]:
        try:
            from bs4 import BeautifulSoup
        except ImportError as e:
            raise RuntimeError('beautifulsoup4 is not installed: pip install -e ".[sources]"') from e
        url = self.cfg.url
        if not url:
            raise ValueError("scrape source needs a url")
        if not self._allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")
        html = self.get(url).text
        return self.parse(BeautifulSoup(html, "html.parser"), url)

    def parse(self, soup, base_url: str) -> list[Signal]:
        p = self.params
        if not p.get("item") or not p.get("title"):
            raise ValueError("scrape source needs params.item and params.title selectors")
        out: list[Signal] = []
        for rank, el in enumerate(soup.select(p["item"])[: int(p.get("max_items", 50))], start=1):
            title = " ".join(self._pick(el, p["title"]).split())
            if not title:
                continue
            link = self._pick(el, p["link"]) if p.get("link") else ""
            link = urljoin(base_url, link) if link else ""
            metrics = {"rank": rank}
            for name, sel in (p.get("metrics") or {}).items():
                n = _number(self._pick(el, sel))
                if n is not None:
                    metrics[name] = n
            native = link or title
            if p.get("id_per") == "day":
                native = f"{native}:{self.today()}"
            out.append(self.signal(native_id=native, url=link, title=title,
                                   text=" ".join(self._pick(el, p["text"]).split()) if p.get("text") else "",
                                   metrics=metrics))
        return out

    @staticmethod
    def _pick(el, spec: str) -> str:
        sel, _, attr = spec.partition("@")
        node = el.select_one(sel) if sel.strip() else el
        if node is None:
            return ""
        return (node.get(attr) or "") if attr else node.get_text(" ", strip=True)


@lru_cache(maxsize=64)
def _fetch_robots(url: str, ua: str) -> str:
    import httpx
    try:
        r = httpx.get(url, headers={"User-Agent": ua}, timeout=15, follow_redirects=True)
        if r.status_code in (401, 403):
            return "User-agent: *\nDisallow: /"
        return r.text if r.status_code == 200 else ""
    except Exception:
        log.debug("robots.txt unreachable: %s", url, exc_info=True)
        return ""


def _robots_cache(c: ScrapeCollector, robots_url: str) -> str:
    """robots.txt fetched once per process (through the collector's client in tests)."""
    if c._client is not None and not c._owns_client:
        r = c.client.get(robots_url)
        if r.status_code in (401, 403):
            return "User-agent: *\nDisallow: /"
        return r.text if r.status_code == 200 else ""
    return _fetch_robots(robots_url, c.settings.user_agent)
