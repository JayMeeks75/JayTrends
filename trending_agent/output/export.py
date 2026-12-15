"""
trending_agent/output/export.py

Export trends, trend history, term series and signals to CSV or JSON for
spreadsheets, notebooks or other tools. Used by `trend export` and scripts/export.py.

    from trending_agent.output.export import export
    path = export(db, "trends", fmt="csv")                  # data/exports/trends-2026-11-27.csv
    path = export(db, "history", fmt="json", days=30)
    path = export(db, "series", term="nvidia", days=60)
    path = export(db, "signals", source="google_trends", days=7, fmt="csv")

What:
  trends    current trends table (label, score, stage, z, velocity, sources, links ...)
  history   score snapshots over time (trend_id, as_of, score, stage)
  series    daily counts for one term (or --top N current trends), per source
  signals   collected items (title, url, source, time, metrics); no full text
  review    blank review sheet for today's top trends (CSV for Excel/Sheets)
"""
from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trending_agent.core.config import Settings, get_settings

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

KINDS = ("trends", "history", "series", "signals", "review")
JSON_COLS = ("terms", "sources", "categories", "regions", "evidence_urls", "metrics")


def _plain(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, str) and v[:1] in "[{":
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _rows(db: Database, kind: str, days: int, term: str | None, source: str | None, top: int,
          min_score: float) -> list[dict]:
    now = datetime.now(UTC)
    since = now - timedelta(days=days)
    if kind == "trends":
        return db.query(
            "SELECT trend_id, label, score, lifecycle_stage AS stage, max_z, velocity, first_seen, last_seen, "
            "categories, sources, regions, terms, summary, evidence_urls, updated_at FROM trends "
            "WHERE last_seen >= ? AND score >= ? ORDER BY score DESC LIMIT ?", [since, min_score, top])
    if kind == "history":
        return db.query(
            "SELECT h.trend_id, t.label, h.as_of, h.score, h.lifecycle_stage AS stage FROM trend_history h "
            "LEFT JOIN trends t USING (trend_id) WHERE h.as_of >= ? ORDER BY h.trend_id, h.as_of", [since])
    if kind == "series":
        if term:
            from trending_agent.extraction.canonicalize import Canonicalizer
            hit = Canonicalizer().canonical(term)
            ids = [hit[0] if hit else term]
        else:
            ids = [r["trend_id"] for r in db.query("SELECT trend_id FROM trends ORDER BY score DESC LIMIT ?", [top])]
        if not ids:
            return []
        return db.query(
            "SELECT o.term_id, t.label, CAST(o.bucket_start AS DATE) AS day, o.source, s.category, "
            "sum(o.count) AS count, round(sum(o.weighted_count), 2) AS weighted FROM term_obs o "
            "LEFT JOIN terms t USING (term_id) "
            "LEFT JOIN (SELECT source, any_value(category) AS category FROM signals GROUP BY source) s USING (source) "
            "WHERE o.bucket_size = '1d' AND o.bucket_start >= ? AND list_contains(?, o.term_id) "
            "GROUP BY ALL ORDER BY o.term_id, day, o.source", [since, ids])
    if kind == "signals":
        sql = ("SELECT id, source, category, fetched_at, published_at, title, url, lang, region, metrics "
               "FROM signals WHERE fetched_at >= ?")
        params: list[Any] = [since]
        if source:
            sql += " AND source = ?"
            params.append(source)
        return db.query(sql + " ORDER BY fetched_at DESC LIMIT 200000", params)
    if kind == "review":
        rows = db.query("SELECT label, score, lifecycle_stage AS stage, categories FROM trends "
                        "WHERE last_seen >= ? ORDER BY score DESC LIMIT ?", [now - timedelta(days=1), top])
        return [{"date": now.date().isoformat(), "rank": i, "trend": r["label"], "score": round(r["score"]),
                 "stage": r["stage"], "categories": r["categories"], "real": "", "seen_elsewhere_first": "",
                 "acted_on": "", "notes": ""} for i, r in enumerate(rows, 1)]
    raise ValueError(f"unknown export '{kind}'; use one of {', '.join(KINDS)}")


def export(db: Database, kind: str = "trends", fmt: str = "csv", out: str | Path | None = None,
           days: int = 30, term: str | None = None, source: str | None = None, top: int = 100,
           min_score: float = 0.0, settings: Settings | None = None) -> tuple[Path, int]:
    """Write the export; returns (path, rows)."""
    if fmt not in ("csv", "json"):
        raise ValueError("format must be csv or json")
    settings = settings or get_settings()
    rows = [{k: _plain(v) for k, v in r.items()} for r in _rows(db, kind, days, term, source, top, min_score)]
    if out is None:
        name = f"{kind}{'-' + term.replace(' ', '_') if term else ''}-{date.today():%Y-%m-%d}.{fmt}"
        out = Path(settings.paths.data_dir) / "exports" / name
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        out.write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    else:
        cols: list[str] = []
        for r in rows:
            cols.extend(k for k in r if k not in cols)
        with out.open("w", newline="", encoding="utf-8-sig") as f:     # BOM so Excel reads UTF-8
            w = csv.DictWriter(f, fieldnames=cols or ["empty"])
            w.writeheader()
            for r in rows:
                w.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
                            for k, v in r.items()})
    return out, len(rows)
