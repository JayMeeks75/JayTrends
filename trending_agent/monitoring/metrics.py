"""
trending_agent/monitoring/metrics.py

Run timings and counts: how much is collected, how long it takes, how big the data is.

    from trending_agent.monitoring.metrics import collect_metrics
    m = collect_metrics(db, days=7)
    m.daily        # per day: runs, errors, fetched, new, seconds
    m.by_category  # signals per category in the window
    m.storage      # table row counts + bytes on disk
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from trending_agent.core.config import Settings, get_settings

if TYPE_CHECKING:
    from trending_agent.storage.db import Database


@dataclass
class Metrics:
    days: int
    daily: list[dict] = field(default_factory=list)
    by_category: list[dict] = field(default_factory=list)
    top_sources: list[dict] = field(default_factory=list)
    storage: dict[str, int] = field(default_factory=dict)
    totals: dict[str, float] = field(default_factory=dict)


def _dir_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


def collect_metrics(db: Database, days: int = 7, settings: Settings | None = None,
                    now: datetime | None = None) -> Metrics:
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    m = Metrics(days=days)
    m.daily = db.query(
        """
        SELECT CAST(started_at AS DATE) AS day, count(*) AS runs,
               count(*) FILTER (WHERE status IN ('error', 'circuit_open')) AS errors,
               sum(signal_count) AS fetched, sum(new_count) AS new,
               round(sum(elapsed_s), 1) AS seconds, sum(requests) AS requests
        FROM source_runs WHERE started_at >= ? GROUP BY 1 ORDER BY 1
        """, [since])
    m.by_category = db.query(
        "SELECT category, count(*) AS signals, count(DISTINCT source) AS sources FROM signals "
        "WHERE fetched_at >= ? GROUP BY 1 ORDER BY 2 DESC", [since])
    m.top_sources = db.query(
        "SELECT source, sum(new_count) AS new, round(avg(elapsed_s), 1) AS avg_seconds, count(*) AS runs "
        "FROM source_runs WHERE started_at >= ? AND status = 'ok' GROUP BY 1 ORDER BY 2 DESC LIMIT 15", [since])
    m.storage = dict(db.stats())
    p = settings.paths
    db_path = Path(p.db_path)
    m.storage["db_bytes"] = sum(x.stat().st_size for x in (db_path, Path(str(db_path) + ".wal")) if x.exists())
    m.storage["raw_bytes"] = _dir_bytes(Path(p.raw_dir))
    m.storage["reports_bytes"] = _dir_bytes(Path(p.reports_dir))
    m.storage["logs_bytes"] = _dir_bytes(Path(p.logs_dir))
    runs = sum(d["runs"] for d in m.daily) or 0
    m.totals = {
        "runs": runs,
        "errors": sum(d["errors"] for d in m.daily),
        "new": sum(d["new"] or 0 for d in m.daily),
        "new_per_day": round(sum(d["new"] or 0 for d in m.daily) / max(len(m.daily), 1)),
        "error_pct": round(sum(d["errors"] for d in m.daily) / runs * 100, 1) if runs else 0.0,
        "terms": int(db.scalar("SELECT count(*) FROM terms") or 0),
        "trends_tracked": int(db.scalar("SELECT count(*) FROM trends WHERE last_seen >= ?",
                                        [now - timedelta(days=14)]) or 0),
    }
    return m


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"
