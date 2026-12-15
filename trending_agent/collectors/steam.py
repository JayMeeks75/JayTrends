"""
trending_agent/collectors/steam.py

Steam games: SteamSpy top lists and Steam's official most-played chart (no key;
STEAM_API_KEY is not needed for these endpoints). The game name is the term.

    - id: steam_games
      type: steam
      title_is_term: true
      dedupe: id
      schedule: "daily 09:00"
      rate_limit: { per_second: 1 }   # SteamSpy allows 1 request/second
      params:
        lists: [top100in2weeks, most_played]
        limit: 50
        lookup_names: 25             # most_played gives app ids; names are looked up (cached)

  top100in2weeks   SteamSpy: most played in the last 2 weeks, with current players (ccu)
  top100forever    SteamSpy: all-time
  most_played      Steam: today's most played by peak players, with last week's rank

One signal per game per list per day.
"""
from __future__ import annotations

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

SPY = "https://steamspy.com/api.php"
MOST_PLAYED = "https://api.steampowered.com/ISteamChartsService/GetMostPlayedGames/v1/"
STORE = "https://store.steampowered.com/app/{appid}/"
SPY_LISTS = {"top100in2weeks", "top100forever", "top100owned"}


def _int(v) -> int:
    try:
        return int(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0


@register("steam")
class SteamCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        lists = self.params.get("lists", ["top100in2weeks", "most_played"])
        limit = int(self.params.get("limit", 50))
        out: list[Signal] = []
        for name in lists:
            if name in SPY_LISTS:
                data = self.get_json(SPY, params={"request": name})
                games = sorted(data.values(), key=lambda g: -_int(g.get("ccu")))[:limit] if isinstance(data, dict) else []
                for rank, g in enumerate(games, start=1):
                    self._remember(g.get("appid"), g.get("name"))
                    out.append(self._signal(name, g.get("appid"), g.get("name"), rank, {
                        "players": _int(g.get("ccu")), "positive": _int(g.get("positive")),
                        "negative": _int(g.get("negative")), "playtime_2weeks": _int(g.get("average_2weeks"))},
                        f"{g.get('developer') or ''} / {g.get('publisher') or ''}".strip(" /")))
            elif name == "most_played":
                ranks = (self.get_json(MOST_PLAYED).get("response") or {}).get("ranks", [])[:limit]
                budget = int(self.params.get("lookup_names", 25))
                for r in ranks:
                    appid = r.get("appid")
                    title = self._name(appid, budget)
                    if title is None:
                        budget = max(budget - 1, 0)
                        continue
                    last = r.get("last_week_rank") or 0
                    out.append(self._signal(name, appid, title, r.get("rank") or 0, {
                        "players": _int(r.get("peak_in_game")), "last_week_rank": last,
                        "rank_change": (last - (r.get("rank") or 0)) if last else 0}))
            else:
                raise ValueError(f"unknown list '{name}'")
        return out

    def _signal(self, lst: str, appid, name, rank: int, metrics: dict, text: str = "") -> Signal:
        metrics["rank"] = rank
        return self.signal(native_id=f"{lst}:{appid}:{self.today()}", url=STORE.format(appid=appid),
                           title=name or str(appid), text=text, lang="en", metrics=metrics)

    def _remember(self, appid, name) -> None:
        if appid and name:
            self.kv.set(f"steam:name:{appid}", name)

    def _name(self, appid, budget: int) -> str | None:
        cached = self.kv.get(f"steam:name:{appid}")
        if cached:
            return cached
        if budget <= 0:
            return None
        try:
            d = self.get_json(SPY, params={"request": "appdetails", "appid": appid})
        except Exception as e:  # noqa: BLE001 - logged and reported
            self.log.debug("name lookup %s failed: %s", appid, e)
            return None
        name = (d or {}).get("name")
        if name:
            self._remember(appid, name)
        return name or None
