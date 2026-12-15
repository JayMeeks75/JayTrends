"""
trending_agent/collectors/generic_json_api.py

Config-driven JSON APIs: no Python needed for simple sources.

    - id: guardian_latest
      type: json_api
      url: https://content.guardianapis.com/search
      auth_env: [GUARDIAN_API_KEY]
      params:
        query: { api-key: "${GUARDIAN_API_KEY}", page-size: 50, order-by: newest }
        headers: {}                       # ${ENV} works here too
        items_path: "$.response.results"  # list of items; omit = whole response is 1 item
        mapping:                          # signal field -> JSON path
          native_id: "$.id"
          title: "$.webTitle"
          url: "$.webUrl"
          published_at: "$.webPublicationDate"
          metrics.rank: "@rank"           # @rank = position in the list (1-based)

    - id: npm_downloads
      type: json_api
      url: "https://api.npmjs.org/downloads/point/last-day/{item}"
      params:
        iterate: [react, vue, svelte]     # one request per item, {item} in url/query
        iterate_from: npm_packages        # or a key from config/watchlists.yaml
        id_per: day                       # make a new signal id each day (counters)
        mapping: { native_id: "$.package", title: "$.package", metrics.downloads: "$.downloads" }

Other params: method (GET/POST), body (JSON for POST), max_items, title_template
("{title} ({item})"), url_template ("https://site/{id}" built from item fields).

History for `trend backfill` (optional): a `backfill` block whose query values replace the live
ones for one past day. Placeholders: {date} (YYYY-MM-DD), {date_compact} (YYYYMMDD),
{start_ts} / {end_ts} (epoch seconds of the day's start / end).

      params:
        backfill:
          query: { from-date: "{date}", to-date: "{date}", order-by: newest }
          pages: 6                # requests per day at most
          page_param: page        # query key for the page number (1-based)
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import load_yaml, secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import from_mapping, pluck

_ENV = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _sub(value: Any, item: str | None = None) -> Any:
    """Replace ${ENV} and {item} in strings / nested dicts / lists."""
    if isinstance(value, str):
        value = _ENV.sub(lambda m: secret(m.group(1)), value)
        return value.replace("{item}", item) if item is not None else value
    if isinstance(value, dict):
        return {k: _sub(v, item) for k, v in value.items()}
    if isinstance(value, list):
        return [_sub(v, item) for v in value]
    return value


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _day_sub(value: Any, day) -> Any:
    from datetime import datetime as _dt
    start = int(_dt(day.year, day.month, day.day, tzinfo=UTC).timestamp())
    reps = {"{date}": day.isoformat(), "{date_compact}": day.strftime("%Y%m%d"),
            "{start_ts}": str(start), "{end_ts}": str(start + 86399)}
    if isinstance(value, str):
        for k, v in reps.items():
            value = value.replace(k, v)
        return value
    if isinstance(value, dict):
        return {k: _day_sub(v, day) for k, v in value.items()}
    if isinstance(value, list):
        return [_day_sub(v, day) for v in value]
    return value


@register("json_api")
class JSONAPICollector(BaseCollector):
    def supports_history(self) -> bool:
        return isinstance(self.params.get("backfill"), dict)

    def history(self, day) -> list[Signal]:
        """One past day using params.backfill (query overrides + paging)."""
        bf = self.params.get("backfill")
        if not isinstance(bf, dict):
            raise NotImplementedError("add a params.backfill block to load history for this source")
        mapping: dict[str, str] = self.params.get("mapping") or {}
        base_q = {**(self.params.get("query") or {}), **_day_sub(bf.get("query") or {}, day)}
        pages, page_param = max(1, int(bf.get("pages", 1))), bf.get("page_param")
        out: list[Signal] = []
        seen: set[str] = set()
        for page in range(1, pages + 1):
            q = {**base_q, **({page_param: page} if page_param else {})}
            batch = self._fetch_one(None, mapping, query=q)
            fresh = [x for x in batch if x.id not in seen]
            seen.update(x.id for x in fresh)
            out.extend(fresh)
            if not page_param or not fresh or len(batch) < int(bf.get("page_size_hint", 1)):
                break
        return out

    def iterate_items(self) -> list[str | None]:
        p = self.params
        items: list[str] = [str(x) for x in p.get("iterate", [])]
        if p.get("iterate_from"):
            wl = load_yaml("watchlists", default={})
            items += [str(x) for x in (wl.get(p["iterate_from"]) or [])]
        return items or [None]

    def fetch(self) -> list[Signal]:
        if not self.cfg.url:
            raise ValueError("json_api source needs a url")
        p = self.params
        mapping: dict[str, str] = p.get("mapping") or {}
        if not mapping:
            raise ValueError("json_api source needs params.mapping")
        out: list[Signal] = []
        errors = 0
        items = self.iterate_items()
        for item in items:
            try:
                out.extend(self._fetch_one(item, mapping))
            except Exception as e:
                if item is None:
                    raise
                errors += 1
                self.log.warning("item %s failed: %s", item, e)
        if items != [None] and errors == len(items):
            raise RuntimeError(f"all {errors} items failed")
        return out

    def _fetch_one(self, item: str | None, mapping: dict[str, str], query: dict | None = None) -> list[Signal]:
        p = self.params
        url = _sub(self.cfg.url, item)
        kw: dict[str, Any] = {"params": _sub(query if query is not None else (p.get("query") or {}), item),
                              "headers": _sub(p.get("headers") or {}, item)}
        method = str(p.get("method", "GET")).upper()
        if method == "POST" and p.get("body") is not None:
            kw["json"] = _sub(p["body"], item)
        data = self.request(method, url, **kw).json()

        rows = pluck(data, p["items_path"], default=[]) if p.get("items_path") else data
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ValueError(f"items_path did not return a list (got {type(rows).__name__})")
        rows = rows[: int(p.get("max_items", 200))]

        suffix = ""
        if p.get("id_per") in ("day", "hour"):
            now = datetime.now(UTC)
            suffix = now.strftime("%Y-%m-%d") if p["id_per"] == "day" else now.strftime("%Y-%m-%dT%H")

        out: list[Signal] = []
        for rank, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                row = {"value": row}
            m = {k: v for k, v in mapping.items() if v != "@rank"}
            sig = from_mapping(row, m, source=self.cfg.id, category=self.cfg.category,
                               region=self.cfg.region, **({"lang": self.cfg.lang} if self.cfg.lang else {}))
            if sig is None:
                continue
            update: dict[str, Any] = {}
            ctx = _SafeDict({**{k: v for k, v in row.items() if isinstance(v, (str, int, float))},
                             "item": item or "", "title": sig.title})
            if p.get("title_template"):
                update["title"] = p["title_template"].format_map(ctx)
            if p.get("url_template") and not sig.url:
                update["url"] = p["url_template"].format_map(ctx)
            ranks = {k.split(".", 1)[1]: float(rank) for k, v in mapping.items() if v == "@rank"}
            if ranks:
                update["metrics"] = {**sig.metrics, **ranks}
            if item is not None or suffix:
                native = str(pluck(row, mapping.get("native_id", ""), "") or sig.url or sig.title)
                key = ":".join(x for x in (item, native, suffix) if x)
                update["id"] = Signal.build(self.cfg.id, self.cfg.category, native_id=key).id
            out.append(sig.model_copy(update=update) if update else sig)
        return out
