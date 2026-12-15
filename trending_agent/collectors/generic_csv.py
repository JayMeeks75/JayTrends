"""
trending_agent/collectors/generic_csv.py

CSV/TSV downloads, configured in YAML (Netflix Top 10, Zillow, Redfin, any data portal).

    - id: netflix_top10
      type: csv
      title_is_term: true
      dedupe: id
      schedule: "daily 12:00"
      url: https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv
      params:
        delimiter: "\\t"             # default: tab for .tsv, comma otherwise
        latest_by: week              # keep only rows with the newest value in this column
        where: { category: ["Films (English)", "TV (English)"] }   # keep rows matching (value or list)
        max_rows: 200
        mapping:                     # signal field -> column name, or a template with {column}
          native_id: "{week}:{category}:{show_title}"
          title: show_title
          text: "{category} · season: {season_title}"
          published_at: week
          metrics.views: weekly_views
          metrics.rank: weekly_rank
          metrics.weeks: cumulative_weeks_in_top_10

Big files are streamed; gzip (.gz) downloads are unpacked automatically. Values like
"N/A" become empty. Numbers with commas ("1,200") are converted.
"""
from __future__ import annotations

import csv
import gzip
import io
import re

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import _metrics, to_utc

_FIELD = re.compile(r"\{([^}]+)\}")
EMPTY = {"", "n/a", "na", "null", "none", "-"}


def _val(row: dict, spec: str) -> str:
    """'column' -> value; 'text {col} more' -> template filled in."""
    if "{" in spec:
        return _FIELD.sub(lambda m: _clean(row.get(m.group(1), "")), spec).strip(" ·:-")
    return _clean(row.get(spec, ""))


def _clean(v) -> str:
    v = (v or "").strip()
    return "" if v.lower() in EMPTY else v


@register("csv")
class CSVCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        if not self.cfg.url:
            raise ValueError("csv source needs a url")
        resp = self.get(self.cfg.url, timeout=self.cfg.timeout or 120)
        raw = resp.content
        if self.cfg.url.endswith(".gz") or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return self.parse(raw.decode(self.params.get("encoding", "utf-8-sig"), errors="replace"))

    def parse(self, text: str) -> list[Signal]:
        p = self.params
        mapping: dict[str, str] = p.get("mapping") or {}
        if "title" not in mapping:
            raise ValueError("csv source needs params.mapping.title")
        delim = p.get("delimiter") or ("\t" if (self.cfg.url or "").split("?")[0].endswith(".tsv") else ",")
        delim = delim.encode().decode("unicode_escape") if "\\" in delim else delim
        rows = list(csv.DictReader(io.StringIO(text), delimiter=delim))
        where = p.get("where") or {}
        for col, want in where.items():
            allowed = {str(w) for w in (want if isinstance(want, list) else [want])}
            rows = [r for r in rows if (r.get(col) or "").strip() in allowed]
        if p.get("latest_by"):
            col = p["latest_by"]
            newest = max(((r.get(col) or "") for r in rows), default="")
            rows = [r for r in rows if (r.get(col) or "") == newest]
        rows = rows[: int(p.get("max_rows", 500))]

        out: list[Signal] = []
        for i, row in enumerate(rows, start=1):
            title = _val(row, mapping["title"])
            if not title:
                continue
            metrics = {}
            for k, spec in mapping.items():
                if k.startswith("metrics."):
                    metrics[k.split(".", 1)[1]] = i if spec == "@rank" else _val(row, spec) or None
            native = _val(row, mapping["native_id"]) if mapping.get("native_id") else f"{title}:{i}"
            if p.get("id_per") == "day":
                native = f"{native}:{self.today()}"
            out.append(self.signal(
                native_id=native,
                url=_val(row, mapping["url"]) if mapping.get("url") else "",
                title=title,
                text=_val(row, mapping["text"]) if mapping.get("text") else "",
                published_at=to_utc(_val(row, mapping["published_at"])) if mapping.get("published_at") else None,
                metrics=_metrics({k: v for k, v in metrics.items() if v is not None}),   # "1,200" -> 1200
            ))
        return out
