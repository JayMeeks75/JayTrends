"""
trending_agent/collectors/twitch.py

Twitch Helix: top games and live viewer totals (free app; TWITCH_CLIENT_ID +
TWITCH_CLIENT_SECRET from dev.twitch.tv/console/apps, app type "Confidential").

    - id: twitch_top
      type: twitch
      title_is_term: true
      dedupe: id
      schedule: "every 1h"
      auth_env: [TWITCH_CLIENT_ID, TWITCH_CLIENT_SECRET]
      rate_limit: { per_minute: 60 }     # Helix allows 800/min
      params:
        games: 50                        # top games by current viewers
        streams_pages: 3                 # x100 live streams sampled to total viewers per game

One signal per game per hour. Title = game/category name; metrics.viewers = viewers
in the sampled top streams. The app access token is cached until it expires.
"""
from __future__ import annotations

import time
from collections import defaultdict

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

TOKEN = "https://id.twitch.tv/oauth2/token"
HELIX = "https://api.twitch.tv/helix"


@register("twitch")
class TwitchCollector(BaseCollector):
    def _token(self) -> str:
        cached = self.kv_get("token")
        if cached and cached.get("expires", 0) > time.time() + 300:
            return cached["token"]
        data = self.post_json(TOKEN, params={"client_id": self.key("TWITCH_CLIENT_ID"),
                                             "client_secret": self.key("TWITCH_CLIENT_SECRET"),
                                             "grant_type": "client_credentials"})
        self.kv_set("token", {"token": data["access_token"], "expires": time.time() + int(data.get("expires_in", 3600))})
        return data["access_token"]

    def fetch(self) -> list[Signal]:
        headers = {"Client-Id": self.key("TWITCH_CLIENT_ID"), "Authorization": f"Bearer {self._token()}"}
        games = self.get_json(f"{HELIX}/games/top", headers=headers,
                              params={"first": min(100, int(self.params.get("games", 50)))}).get("data") or []
        viewers: dict[str, int] = defaultdict(int)
        streams: dict[str, int] = defaultdict(int)
        cursor = None
        for _ in range(int(self.params.get("streams_pages", 3))):
            q = {"first": 100, **({"after": cursor} if cursor else {})}
            page = self.get_json(f"{HELIX}/streams", headers=headers, params=q)
            for s in page.get("data") or []:
                viewers[s.get("game_id", "")] += int(s.get("viewer_count") or 0)
                streams[s.get("game_id", "")] += 1
            cursor = (page.get("pagination") or {}).get("cursor")
            if not cursor:
                break
        hour = time.strftime("%Y-%m-%dT%H", time.gmtime())
        out = []
        for rank, g in enumerate(games, start=1):
            if not g.get("name"):
                continue
            gid = g.get("id", "")
            out.append(self.signal(
                native_id=f"game:{gid}:{hour}",
                url=f"https://www.twitch.tv/directory/category/{g.get('name', '').lower().replace(' ', '-')}",
                title=g["name"], lang="en",
                metrics={"viewers": viewers.get(gid, 0), "streams": streams.get(gid, 0), "rank": rank}))
        return out
