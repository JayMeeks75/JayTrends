"""
trending_agent/collectors/bluesky_firehose.py

Bluesky, two free, keyless sources:

  bluesky_firehose  samples the public post stream (Jetstream, JSON over websocket)
                    for `sample_seconds` each run. Every post in the sample is a signal,
                    so term counts reflect what people are posting right now.
  bluesky_trends    Bluesky's own trending topics (public API), with post counts.

    - id: bluesky_firehose
      type: bluesky_firehose
      schedule: "every 30m"
      params:
        sample_seconds: 60           # ~20 English posts/second -> ~1,200 posts per run
        langs: [en]                  # [] = every language
        max_posts: 3000
        min_chars: 20
        max_per_author: 2            # bots post constantly; keep 2 posts per account per sample
        max_hashtags: 5              # 6+ hashtags = shop/promo spam

    - id: bluesky_trends
      type: bluesky_trends
      schedule: "every 30m"

Privacy: posts are stored without author ids or links (spec section 11). The post
id is a hash, so repeats are still detected.
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal, make_id
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

JETSTREAM = "wss://jetstream2.us-east.bsky.network/subscribe?wantedCollections=app.bsky.feed.post"
TRENDS = "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends"


def _langs(record: dict) -> list[str]:
    return [str(x).split("-")[0].lower() for x in record.get("langs") or []]


def _hashtags(record: dict) -> list[str]:
    tags = []
    for f in record.get("facets") or []:
        for feat in f.get("features") or []:
            if feat.get("$type", "").endswith("#tag") and feat.get("tag"):
                tags.append(feat["tag"])
    return tags


def _embed_title(record: dict) -> str:
    ext = (record.get("embed") or {}).get("external") or {}
    return ext.get("title") or ""


@register("bluesky_firehose")
class BlueskyFirehoseCollector(BaseCollector):
    def messages(self, seconds: float):
        """Yield decoded Jetstream messages for `seconds`. Tests replace this."""
        from websockets.sync.client import connect

        deadline = time.monotonic() + seconds
        url = self.params.get("url", JETSTREAM)
        with connect(url, open_timeout=15, close_timeout=5, max_size=2 ** 21,
                     user_agent_header=self.settings.user_agent) as ws:
            self.requests += 1
            while (left := deadline - time.monotonic()) > 0:
                try:
                    raw = ws.recv(timeout=min(left, 10))
                except TimeoutError:
                    break
                yield json.loads(raw)

    def fetch(self) -> list[Signal]:
        p = self.params
        seconds = float(p.get("sample_seconds", 60))
        wanted = {x.lower() for x in p.get("langs", ["en"])}
        max_posts = int(p.get("max_posts", 3000))
        min_chars = int(p.get("min_chars", 20))
        per_author = int(p.get("max_per_author", 2))
        max_tags = int(p.get("max_hashtags", 5))
        seen: dict[str, int] = {}                      # author -> posts kept (in memory only)
        out: list[Signal] = []
        for m in self.messages(seconds):
            c = m.get("commit") or {}
            if m.get("kind") != "commit" or c.get("operation") != "create" or c.get("collection") != "app.bsky.feed.post":
                continue
            r = c.get("record") or {}
            if r.get("reply"):                          # replies are conversation, not topics
                continue
            text = (r.get("text") or "").strip()
            langs = _langs(r)
            if len(text) < min_chars or (wanted and not wanted.intersection(langs)):
                continue
            tags = _hashtags(r)
            if len(set(tags)) > max_tags or text.count("#") > max_tags:
                continue
            author = m.get("did", "")
            if seen.get(author, 0) >= per_author:
                continue
            seen[author] = seen.get(author, 0) + 1
            title = _embed_title(r)
            body = text + (("\n" + " ".join("#" + t for t in tags if "#" + t not in text)) if tags else "")
            out.append(self.signal(
                native_id=make_id(m.get("did", ""), c.get("rkey", "")),   # hashed: no author id stored
                title=title,
                text=body,
                published_at=to_utc(r.get("createdAt")),
                lang=langs[0] if langs else "und",
            ))
            if len(out) >= max_posts:
                break
        return out


@register("bluesky_trends")
class BlueskyTrendsCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        data = self.get_json(TRENDS, params={"limit": int(self.params.get("limit", 25))})
        hour = datetime.now(UTC).strftime("%Y-%m-%dT%H")
        out = []
        for rank, t in enumerate(data.get("trends", []), start=1):
            name = t.get("displayName") or t.get("topic")
            if not name:
                continue
            link = t.get("link") or ""
            out.append(self.signal(
                native_id=f"{t.get('topic', name)}:{hour}",            # one observation per topic per hour
                url=f"https://bsky.app{link}" if link.startswith("/") else link,
                title=name,
                text=t.get("description") or "",
                published_at=to_utc(t.get("startedAt")),
                lang="en",
                metrics={"posts": t.get("postCount") or 0, "rank": rank},
            ))
        return out
