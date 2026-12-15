"""
trending_agent/collectors/mastodon.py

Mastodon trends per instance (public API, no key): trending hashtags, links and posts.

    - id: mastodon_trends
      type: mastodon
      dedupe: id
      schedule: "every 1h"
      params:
        instances: [mastodon.social, fosstodon.org, mastodon.online]
        kinds: [tags, links, statuses]
        limit: 20                    # per kind per instance (max 20 tags, 20 links, 40 statuses)

  tags      "#name" with today's uses and accounts (from the 7-day history)
  links     shared news links: title, description, publisher
  statuses  trending posts: text only. No account names or post links are stored.

Ids include the day, so a hashtag trending three days in a row counts three times.
The same tag on several instances counts once per instance.
"""
from __future__ import annotations

import html
import re

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal, make_id
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

_TAGS = re.compile(r"<[^>]+>")
LIMITS = {"tags": 20, "links": 20, "statuses": 40}


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s or "", flags=re.IGNORECASE)
    return html.unescape(_TAGS.sub("", s)).strip()


@register("mastodon")
class MastodonCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        instances = self.params.get("instances", ["mastodon.social"])
        kinds = self.params.get("kinds", ["tags", "links", "statuses"])
        out: list[Signal] = []
        failures = []
        for inst in instances:
            for kind in kinds:
                if kind not in LIMITS:
                    raise ValueError(f"unknown kind '{kind}'; use tags, links, statuses")
                limit = min(int(self.params.get("limit", 20)), LIMITS[kind])
                try:
                    items = self.get_json(f"https://{inst}/api/v1/trends/{kind}", params={"limit": limit})
                except Exception as e:  # noqa: BLE001 - one instance down must not stop the rest
                    failures.append(f"{inst}/{kind}: {e}")
                    self.log.warning("mastodon %s %s failed: %s", inst, kind, e)
                    continue
                out.extend(getattr(self, f"_{kind}")(inst, items or []))
        if failures and not out:
            raise RuntimeError("; ".join(failures[:3]))
        return out

    def _tags(self, inst: str, items: list[dict]) -> list[Signal]:
        out = []
        for rank, t in enumerate(items, start=1):
            name = t.get("name")
            if not name:
                continue
            today = (t.get("history") or [{}])[0]
            out.append(self.signal(
                native_id=f"{inst}:tag:{name.lower()}:{self.today()}",
                url=t.get("url") or f"https://{inst}/tags/{name}",
                title=f"#{name}",
                metrics={"uses": int(today.get("uses") or 0), "posts": int(today.get("accounts") or 0),
                         "rank": rank},
            ))
        return out

    def _links(self, inst: str, items: list[dict]) -> list[Signal]:
        out = []
        for rank, ln in enumerate(items, start=1):
            if not ln.get("url") or not ln.get("title"):
                continue
            today = (ln.get("history") or [{}])[0]
            text = " ".join(p for p in (ln.get("description") or "", f"({ln['provider_name']})"
                                        if ln.get("provider_name") else "") if p)
            out.append(self.signal(
                native_id=f"{inst}:link:{ln['url']}:{self.today()}",
                url=ln["url"],
                title=ln["title"],
                text=text,
                published_at=to_utc(ln.get("published_at")),
                lang=ln.get("language") or "und",
                metrics={"posts": int(today.get("accounts") or 0), "uses": int(today.get("uses") or 0), "rank": rank},
            ))
        return out

    def _statuses(self, inst: str, items: list[dict]) -> list[Signal]:
        out = []
        for rank, st in enumerate(items, start=1):
            text = strip_html(st.get("content") or "")
            if st.get("spoiler_text"):
                text = f"{st['spoiler_text']}\n{text}"
            if len(text) < 20:
                continue
            tags = [t.get("name") for t in st.get("tags") or [] if t.get("name")]
            if tags:
                text += "\n" + " ".join(f"#{t}" for t in tags if f"#{t}".lower() not in text.lower())
            card = st.get("card") or {}
            out.append(self.signal(
                native_id=make_id(inst, str(st.get("id")), self.today()),   # no account or link stored
                title=card.get("title") or "",
                text=text,
                published_at=to_utc(st.get("created_at")),
                lang=st.get("language") or "und",
                metrics={"likes": st.get("favourites_count") or 0, "shares": st.get("reblogs_count") or 0,
                         "comments": st.get("replies_count") or 0, "rank": rank},
            ))
        return out
