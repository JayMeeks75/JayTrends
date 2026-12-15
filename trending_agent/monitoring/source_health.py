"""
trending_agent/monitoring/source_health.py

Per-source health from the source_runs table, joined with each source's config.

    from trending_agent.monitoring.source_health import source_health
    for h in source_health(db): print(h.source, h.state, h.problem)

For every configured source (and any that ran but are no longer configured):

  state        ok | failing | stale | paused | skipped | never_run | disabled
  last_ok      last successful run
  streak       failures in a row (since the last success)
  error_pct    share of runs that failed in the window
  avg_new      new items per successful run
  avg_seconds  run time
  quota        requests today / per_day limit (sources with a daily limit)
  problem      one-line reason when the state isn't ok

"stale" = enabled and ready, but no successful run for 3x its schedule interval
(or 30 hours for daily sources) - the scheduler isn't reaching it, or it keeps failing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core.config import SourceConfig, load_sources
from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)

if TYPE_CHECKING:
    from trending_agent.storage.db import Database


@dataclass
class SourceHealth:
    source: str
    category: str
    enabled: bool
    schedule: str | None
    state: str
    runs: int = 0
    ok_runs: int = 0
    error_pct: float = 0.0
    streak: int = 0
    last_status: str | None = None
    last_run: datetime | None = None
    last_ok: datetime | None = None
    last_error: str = ""
    avg_new: float = 0.0
    avg_seconds: float = 0.0
    new_total: int = 0
    requests_today: int = 0
    per_day: float | None = None
    problem: str = ""

    @property
    def quota_pct(self) -> float | None:
        return (self.requests_today / self.per_day * 100) if self.per_day else None

    @property
    def healthy(self) -> bool:
        return self.state in ("ok", "skipped", "disabled")


def expected_gap(schedule: str | None) -> timedelta:
    """How long between runs a schedule implies."""
    from trending_agent.core.backfill import runs_per_day
    per_day = runs_per_day(schedule, default=24)
    return timedelta(days=1) / per_day


def _stale_after(schedule: str | None) -> timedelta:
    gap = expected_gap(schedule)
    return timedelta(hours=30) if gap >= timedelta(hours=23) else max(gap * 3, timedelta(minutes=45))


def source_health(db: Database, sources: list[SourceConfig] | None = None, days: int = 7,
                  now: datetime | None = None) -> list[SourceHealth]:
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if sources is None:
        try:
            sources = load_sources(enabled_only=False)
        except Exception:
            log.warning("source configs unreadable; health from stored runs only", exc_info=True)
            sources = []
    cfg_by = {c.id: c for c in sources}

    stats = {r["source"]: r for r in db.query(
        """
        SELECT source, any_value(category) AS category, count(*) AS runs,
               count(*) FILTER (WHERE status = 'ok') AS ok_runs,
               avg(CASE WHEN status IN ('error', 'circuit_open') THEN 1.0 ELSE 0.0 END) * 100 AS error_pct,
               max(started_at) AS last_run,
               max(started_at) FILTER (WHERE status = 'ok') AS last_ok,
               arg_max(status, started_at) AS last_status,
               arg_max(error, started_at) FILTER (WHERE status <> 'ok') AS last_error,
               avg(new_count) FILTER (WHERE status = 'ok') AS avg_new,
               avg(elapsed_s) FILTER (WHERE status <> 'skipped') AS avg_seconds,
               sum(new_count) AS new_total,
               sum(requests) FILTER (WHERE started_at >= ?) AS requests_today
        FROM source_runs WHERE started_at >= ? GROUP BY source
        """, [day_start, since])}

    streaks = {r["source"]: int(r["n"]) for r in db.query(
        """
        SELECT r.source, count(*) AS n FROM source_runs r
        LEFT JOIN (SELECT source, max(started_at) AS t FROM source_runs WHERE status = 'ok' GROUP BY source) k
          USING (source)
        WHERE r.status IN ('error', 'circuit_open') AND (k.t IS NULL OR r.started_at > k.t)
        GROUP BY r.source
        """)}
    ever_ok = {r["source"]: r["t"] for r in db.query(
        "SELECT source, max(started_at) AS t FROM source_runs WHERE status = 'ok' GROUP BY source")}

    out: list[SourceHealth] = []
    for sid in sorted(set(cfg_by) | set(stats)):
        cfg, st = cfg_by.get(sid), stats.get(sid) or {}
        h = SourceHealth(
            source=sid, category=str(cfg.category) if cfg else (st.get("category") or "?"),
            enabled=bool(cfg and cfg.enabled), schedule=cfg.schedule if cfg else None, state="ok",
            runs=int(st.get("runs") or 0), ok_runs=int(st.get("ok_runs") or 0),
            error_pct=round(float(st.get("error_pct") or 0), 1), streak=streaks.get(sid, 0),
            last_status=st.get("last_status"), last_run=st.get("last_run"),
            last_ok=st.get("last_ok") or ever_ok.get(sid), last_error=(st.get("last_error") or "")[:200],
            avg_new=round(float(st.get("avg_new") or 0), 1), avg_seconds=round(float(st.get("avg_seconds") or 0), 1),
            new_total=int(st.get("new_total") or 0), requests_today=int(st.get("requests_today") or 0),
            per_day=(cfg.rate_limit.per_day if cfg else None),
        )
        if cfg is None:
            h.state, h.problem = "disabled", "no longer in config"
        elif not cfg.enabled:
            h.state = "disabled"
        elif cfg.missing_keys():
            h.state, h.problem = "skipped", f"needs {', '.join(cfg.missing_keys())}"
        elif h.runs == 0 and h.last_ok is None:
            h.state, h.problem = "never_run", "no runs recorded yet"
        elif h.last_status == "circuit_open":
            h.state, h.problem = "paused", f"{h.streak} failures in a row; retried automatically"
        elif h.streak >= 3 or (h.last_ok is None and h.streak >= 1):
            h.state, h.problem = "failing", f"{h.streak} failure{'s' if h.streak > 1 else ''} in a row: {h.last_error[:100]}"
        elif h.last_ok is None or now - h.last_ok > _stale_after(cfg.schedule):
            ago = "never" if h.last_ok is None else f"{(now - h.last_ok).total_seconds() / 3600:.0f} h ago"
            h.state, h.problem = "stale", f"last success {ago} (schedule {cfg.schedule or 'default'})"
        elif h.last_status == "error":
            h.state, h.problem = "ok", f"last run failed: {h.last_error[:100]}"
        if h.quota_pct is not None and h.quota_pct >= 80 and not h.problem:
            h.problem = f"{h.quota_pct:.0f}% of daily quota used"
        out.append(h)
    return out


def problems(db: Database, **kw) -> list[SourceHealth]:
    """Only sources that need attention (failing, stale, paused)."""
    return [h for h in source_health(db, **kw) if h.state in ("failing", "stale", "paused")]
