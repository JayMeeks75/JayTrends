"""
trending_agent/collectors/reddit.py

Reddit API (app-only OAuth, read-only).

    - id: reddit_tech
      type: reddit
      auth_env: [REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, REDDIT_USER_AGENT]
      rate_limit: { per_minute: 60 }      # Reddit free tier allows 100/min
      params:
        subreddits: [technology, programming, gadgets]
        listing: rising                   # hot | rising | new | top
        time: day                         # for top: hour | day | week
        limit: 100                        # per request, max 100
        per_request: 10                   # subreddits combined per request (r/a+b+c)
        include_nsfw: false
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API = "https://oauth.reddit.com"
LISTINGS = {"hot", "rising", "new", "top"}

_token: dict[str, Any] = {"value": None, "expires": 0.0}
_token_lock = threading.Lock()


@register("reddit")
class RedditCollector(BaseCollector):
    @property
    def user_agent(self) -> str:
        return self.key("REDDIT_USER_AGENT") or self.settings.user_agent

    def token(self) -> str:
        with _token_lock:
            if _token["value"] and time.time() < _token["expires"] - 60:
                return _token["value"]
            resp = self.request(
                "POST", TOKEN_URL,
                auth=(self.key("REDDIT_CLIENT_ID"), self.key("REDDIT_CLIENT_SECRET")),
                data={"grant_type": "client_credentials"},
                headers={"User-Agent": self.user_agent},
            )
            data = resp.json()
            if "access_token" not in data:
                raise RuntimeError(f"no access token: {data}")
            _token.update(value=data["access_token"], expires=time.time() + float(data.get("expires_in", 3600)))
            return _token["value"]

    def fetch(self) -> list[Signal]:
        p = self.params
        subs = [s.strip().removeprefix("r/") for s in p.get("subreddits", []) if s.strip()]
        if not subs:
            raise ValueError("params.subreddits is empty")
        listing = p.get("listing", "hot")
        if listing not in LISTINGS:
            raise ValueError(f"listing must be one of {sorted(LISTINGS)}")
        per = max(1, int(p.get("per_request", 10)))
        query: dict[str, Any] = {"limit": min(100, int(p.get("limit", 100))), "raw_json": 1}
        if listing == "top":
            query["t"] = p.get("time", "day")

        out: list[Signal] = []
        for i in range(0, len(subs), per):
            group = "+".join(subs[i:i + per])
            headers = {"Authorization": f"bearer {self.token()}", "User-Agent": self.user_agent}
            data = self.get_json(f"{API}/r/{group}/{listing}", params=query, headers=headers)
            for child in data.get("data", {}).get("children", []):
                sig = self._to_signal(child.get("data", {}))
                if sig:
                    out.append(sig)
        return out

    def _to_signal(self, d: dict[str, Any]) -> Signal | None:
        if not d or d.get("stickied"):
            return None
        if d.get("over_18") and not self.params.get("include_nsfw", False):
            return None
        created = d.get("created_utc")
        published = datetime.fromtimestamp(created, tz=UTC) if created else None
        sub = d.get("subreddit", "")
        text = d.get("selftext") or ""
        if not d.get("is_self") and d.get("url"):
            text = f"{text}\n{d['url']}".strip()
        return self.signal(
            native_id=d.get("name") or d.get("id", ""),
            url=f"https://www.reddit.com{d.get('permalink', '')}",
            title=d.get("title", ""),
            text=f"r/{sub}: {text}" if sub else text,
            published_at=published,
            lang="en",
            metrics={
                "score": d.get("score", 0),
                "comments": d.get("num_comments", 0),
                "upvote_ratio": d.get("upvote_ratio", 0),
                "awards": d.get("total_awards_received", 0),
                "crossposts": d.get("num_crossposts", 0),
            },
        )
