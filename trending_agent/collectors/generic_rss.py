"""
trending_agent/collectors/generic_rss.py

Any RSS/Atom feed. One source entry can cover one feed or a whole feeds file.

    # config/sources/news.yaml
    - id: news_rss
      type: rss
      schedule: "every 30m"
      rate_limit: { per_second: 4 }
      params:
        feeds_file: feeds/news_rss.yaml     # relative to config/
        max_age_days: 3                     # ignore older entries
        max_per_feed: 50

    - id: some_blog
      type: rss
      url: https://example.com/feed.xml     # single feed
      lang: en

Each signal's `source` is "rss_<feed name>" so every outlet counts as its own
source when trends are confirmed across sources. One broken feed is logged and
skipped; the run only fails if every feed fails.

Per feed (kept in the state store):
  - conditional GET: the ETag / Last-Modified of the last answer is sent back, and
    a 304 Not Modified costs no download and no parsing;
  - cooldown: after `feed_fail_limit` failures in a row (default 3) the feed is
    skipped for `feed_cooldown_hours` (default 24), then tried once again.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import feedparser
import httpx

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import load_yaml
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import clean_text, clean_title, to_utc


def _slug(s: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in s.lower()).strip("_")[:40]


@register("rss")
class RSSCollector(BaseCollector):
    def feeds(self) -> list[dict[str, Any]]:
        p = self.params
        feeds: list[dict[str, Any]] = []
        if p.get("feeds_file"):
            data = load_yaml(p["feeds_file"], default={})
            feeds.extend((data or {}).get("feeds", []) if isinstance(data, dict) else data or [])
        feeds.extend(p.get("feeds", []))
        if self.cfg.url:
            feeds.append({"name": p.get("name", self.cfg.id), "url": self.cfg.url})
        out = []
        for f in feeds:
            if isinstance(f, str):
                f = {"url": f}
            if not f.get("url") or f.get("enabled") is False:
                continue
            f.setdefault("name", _slug(f["url"].split("//")[-1].split("/")[0]))
            out.append(f)
        return out

    # ------------------------------------------------------------ feed state
    def _load_state(self, name: str) -> dict[str, Any]:
        try:
            st = self.kv_get(f"feed:{name}", {})
            return dict(st) if isinstance(st, dict) else {}
        except Exception:
            self.log.debug("feed state unreadable: %s", name, exc_info=True)
            return {}

    def _save_state(self, name: str, state: dict[str, Any]) -> None:
        try:
            self.kv_set(f"feed:{name}", state)
        except Exception:
            self.log.debug("feed state not saved: %s", name, exc_info=True)

    @staticmethod
    def _cooling(state: dict[str, Any], now: datetime) -> bool:
        until = state.get("skip_until")
        if not until:
            return False
        try:
            return datetime.fromisoformat(until) > now
        except (TypeError, ValueError):
            return False

    # ------------------------------------------------------------------ fetch
    def fetch(self) -> list[Signal]:
        feeds = self.feeds()
        if not feeds:
            raise ValueError("no feeds configured (params.feeds_file / params.feeds / url)")
        workers = int(self.params.get("workers", 6))
        fail_limit = max(1, int(self.params.get("feed_fail_limit", 3)))
        cooldown = timedelta(hours=float(self.params.get("feed_cooldown_hours", 24)))
        now = datetime.now(UTC)

        # state is read and written here, on one thread; workers only do HTTP + parsing
        states = {f["name"]: self._load_state(f["name"]) for f in feeds}
        active = [f for f in feeds if not self._cooling(states[f["name"]], now)]
        cooling = [f["name"] for f in feeds if f not in active]
        if cooling:
            self.log.info("%d feed(s) cooling down after repeated failures: %s", len(cooling), ", ".join(cooling))

        signals: list[Signal] = []
        errors: list[str] = []
        unchanged = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = pool.map(lambda f: self._fetch_feed_safe(f, states[f["name"]]), active)
            for feed, result in zip(active, results, strict=True):
                name = feed["name"]
                st = states[name]
                if isinstance(result, Exception):
                    st["fails"] = int(st.get("fails", 0)) + 1
                    st["last_error"] = str(result)[:200]
                    errors.append(f"{name}: {result}")
                    if st["fails"] >= fail_limit:
                        st["skip_until"] = (now + cooldown).isoformat()
                        self.log.warning("feed %s failed %d times in a row; skipping it for %.0f h",
                                         name, st["fails"], cooldown.total_seconds() / 3600)
                else:
                    items, validators = result
                    if items is None:
                        unchanged += 1
                    else:
                        signals.extend(items)
                    st = {k: v for k, v in validators.items() if v}      # success: clear failures
                states[name] = st
                self._save_state(name, st)
        for e in errors:
            self.log.warning("feed failed - %s", e)
        if unchanged:
            self.log.debug("%d feed(s) unchanged since last pass (304)", unchanged)
        if active and errors and len(errors) == len(active):
            raise RuntimeError(f"all {len(active)} feeds failed; first: {errors[0]}")
        self.feed_errors = errors
        return signals

    def _fetch_feed_safe(self, feed: dict[str, Any], state: dict[str, Any] | None = None
                         ) -> tuple[list[Signal] | None, dict[str, str]] | Exception:
        try:
            return self._fetch_feed_conditional(feed, state or {})
        except Exception as e:  # noqa: BLE001 - one feed must not stop the rest
            return e

    def _fetch_feed_conditional(self, feed: dict[str, Any], state: dict[str, Any]
                                ) -> tuple[list[Signal] | None, dict[str, str]]:
        """(signals, validators); signals is None when the server answered 304 Not Modified."""
        headers = {"Accept": "application/rss+xml, application/atom+xml, */*"}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("modified"):
            headers["If-Modified-Since"] = state["modified"]
        kept = {"etag": state.get("etag", ""), "modified": state.get("modified", "")}
        try:
            resp = self.get(feed["url"], headers=headers)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 304:
                return None, kept
            raise
        validators = {"etag": resp.headers.get("ETag", ""), "modified": resp.headers.get("Last-Modified", "")}
        return self._parse_feed(feed, resp.content), validators

    def _fetch_feed(self, feed: dict[str, Any]) -> list[Signal]:
        """Plain fetch + parse of one feed (no state)."""
        resp = self.get(feed["url"], headers={"Accept": "application/rss+xml, application/atom+xml, */*"})
        return self._parse_feed(feed, resp.content)

    def _parse_feed(self, feed: dict[str, Any], content: bytes) -> list[Signal]:
        parsed = feedparser.parse(content)
        if parsed.bozo and not parsed.entries:
            raise ValueError(f"unparseable feed ({type(parsed.bozo_exception).__name__})")

        now = datetime.now(UTC)
        max_age = timedelta(days=float(self.params.get("max_age_days", 3)))
        limit = int(self.params.get("max_per_feed", 50))
        source = f"rss_{_slug(feed['name'])}"
        lang = feed.get("lang") or self.cfg.lang or (parsed.feed.get("language") or "und")
        region = feed.get("region") or self.cfg.region

        out: list[Signal] = []
        for e in parsed.entries[:limit]:
            published = to_utc(e.get("published_parsed") or e.get("updated_parsed")
                               or e.get("published") or e.get("updated"))
            if published and now - published > max_age:
                continue
            link = e.get("link") or ""
            title = clean_title(e.get("title"))
            if not (title or link):
                continue
            summary = e.get("summary") or ""
            if not summary and e.get("content"):
                summary = e["content"][0].get("value", "")
            metrics: dict[str, float] = {}
            if "slash_comments" in e:
                try:
                    metrics["comments"] = float(e["slash_comments"])
                except (TypeError, ValueError):
                    pass
            out.append(Signal.build(
                source, self.cfg.category,
                native_id=e.get("id") or e.get("guid") or link or title,
                url=link, title=title, text=clean_text(summary),
                published_at=published, lang=lang, region=region, metrics=metrics,
            ))
        return out
