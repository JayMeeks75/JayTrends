"""
trending_agent/core/scheduler.py

`trend run`: one long-running process that collects every enabled source on its own
schedule, re-scores trends, and writes the daily report. Ctrl+C stops it.

Schedules (the `schedule:` key of each source, and the `run:` block in settings.yaml):
    "every 15m" | "every 2h" | "every 1d"       fixed interval
    "daily 06:30"                               once a day, local time (settings.timezone)
    "cron 0 */2 * * *"                          any crontab expression, local time

Jobs run one at a time (DuckDB allows one writer), oldest-due first. A job that is
late because another one was running still runs; if it was missed more than once it
runs once, not several times in a row.

    from trending_agent.core.scheduler import build_scheduler, plan
    for job in plan(): print(job)              # what would run, without starting
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from trending_agent.core.config import (
    Settings,
    SourceConfig,
    get_settings,
    load_sources,
)
from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)

_EVERY = re.compile(r"^every\s+(\d+)\s*(s|sec|m|min|h|hr|hour|d|day)s?$", re.IGNORECASE)
_DAILY = re.compile(r"^daily\s+(\d{1,2}):(\d{2})$", re.IGNORECASE)
UNITS = {"s": "seconds", "sec": "seconds", "m": "minutes", "min": "minutes", "h": "hours", "hr": "hours",
         "hour": "hours", "d": "days", "day": "days"}

DEFAULT_RUN = {"detect": "every 1h", "report": "daily 07:00", "retention": "daily 03:30", "backup": "daily 03:45",
               "content": "daily 07:15", "content_metrics": "daily 06:30",
               "html_report": True,
               "stagger_seconds": 5, "run_on_start": True}


class ScheduleError(ValueError):
    pass


def parse_schedule(text: str | None, tz: str = "UTC"):
    """Schedule string -> APScheduler trigger."""
    s = (text or "").strip()
    zone = ZoneInfo(tz)
    if m := _EVERY.match(s):
        n = int(m.group(1))
        if n <= 0:
            raise ScheduleError(f"interval must be > 0: '{s}'")
        unit = UNITS[m.group(2).lower()]
        if unit == "seconds" and n < 60:
            raise ScheduleError(f"interval under a minute is too aggressive: '{s}'")
        return IntervalTrigger(**{unit: n}, timezone=zone)
    if m := _DAILY.match(s):
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            raise ScheduleError(f"bad time in '{s}'")
        return CronTrigger(hour=h, minute=mi, timezone=zone)
    if s.lower().startswith("cron "):
        try:
            return CronTrigger.from_crontab(s[5:].strip(), timezone=zone)
        except ValueError as e:
            raise ScheduleError(f"bad crontab in '{s}': {e}") from e
    raise ScheduleError(f"unknown schedule '{s}' (use 'every 15m', 'daily 06:30' or 'cron <expr>')")


def is_interval(text: str | None) -> bool:
    return bool(_EVERY.match((text or "").strip()))


@dataclass
class PlannedJob:
    id: str
    kind: str                 # collect | detect | report
    schedule: str
    next_run: datetime | None
    note: str = ""


def _run_cfg(settings: Settings) -> dict:
    run = dict(DEFAULT_RUN)
    run.update(getattr(settings, "run", None) or {})
    return run


# ---------------------------------------------------------------- jobs ---

def collect_job(cfg: SourceConfig) -> None:
    from trending_agent.core.runner import run_collection
    t0 = time.perf_counter()
    try:
        summary = run_collection(sources=[cfg], show_progress=False)
    except Exception:
        log.exception("collect %s crashed", cfg.id)
        return
    for s in summary.sources:
        msg = f"{s.source}: {s.status} {s.new} new, {s.terms} terms ({time.perf_counter() - t0:.0f}s)"
        (log.info if s.status in ("ok", "skipped") else log.warning)(msg + (f" - {s.error}" if s.error else ""))


def detect_job() -> None:
    """Score trends, summarize the top ones, send alerts."""
    from trending_agent.detection.engine import detect
    from trending_agent.scoring.rank import save_trends
    from trending_agent.storage.db import get_db
    try:
        db = get_db()
        result = detect(db)
        if result.trends:
            save_trends(db, result.trends)
        top = ", ".join(f"{t.label} ({t.score:.0f})" for t in result.trends[:5])
        log.info("detect: %d trends%s", len(result.trends), f" - top: {top}" if top else "")
    except Exception:
        log.exception("detect crashed")
        return
    try:
        from trending_agent.intelligence.summarize import summarize_trends
        summarize_trends(db, result.trends)
    except Exception:
        log.exception("summaries failed")
    try:
        from trending_agent.output.alerts import find_alerts, send_alerts
        alerts = find_alerts(db, result.trends)
        if alerts:
            send_alerts(alerts)
    except Exception:
        log.exception("alerts failed")


def report_job() -> None:
    from trending_agent.output.report_md import write_reports
    from trending_agent.storage.db import get_db
    try:
        paths, _ = write_reports(get_db(), html=bool(_run_cfg(get_settings()).get("html_report", True)))
        log.info("report written: %s", ", ".join(str(p) for p in paths))
    except Exception:
        log.exception("report crashed")


def content_job() -> None:
    """Draft content for today's best trends (after the report, so briefings exist)."""
    from trending_agent.content.pipeline import run_content
    from trending_agent.storage.db import get_db
    try:
        run = run_content(get_db())
        log.info("content: %d drafted, %d kept, %d trends skipped (%s)", len(run.made), len(run.kept),
                 len(run.skipped), "llm" if run.llm else "rules")
    except Exception:
        log.exception("content crashed")


def content_metrics_job() -> None:
    from trending_agent.content.metrics import fetch_metrics
    from trending_agent.storage.db import get_db
    try:
        n = fetch_metrics(get_db())
        if n:
            log.info("content metrics: %d published item(s) updated", n)
    except Exception:
        log.exception("content metrics crashed")


def backup_job() -> None:
    from trending_agent.storage.backup import run_backup
    from trending_agent.storage.db import get_db
    try:
        run_backup(get_db())
    except Exception:
        log.exception("backup crashed")


def retention_job() -> None:
    from trending_agent.storage.db import get_db
    from trending_agent.storage.retention import run_retention
    try:
        run_retention(get_db())
    except Exception:
        log.exception("retention crashed")


# ------------------------------------------------------------ building ---

def build_scheduler(settings: Settings | None = None, sources: list[SourceConfig] | None = None,
                    run_on_start: bool | None = None, now: datetime | None = None,
                    jobs: dict[str, Callable] | None = None,
                    last_ok: dict[str, datetime] | None = None) -> tuple[BlockingScheduler, list[PlannedJob]]:
    """Scheduler with one job per ready source plus detect + report. Not started.

    last_ok: source id -> last successful run. With run_on_start, a once-a-day source that
    hasn't succeeded in the last 20 hours also runs right away instead of waiting for its time.
    """
    settings = settings or get_settings()
    tz = settings.timezone
    run = _run_cfg(settings)
    first = run["run_on_start"] if run_on_start is None else run_on_start
    stagger = float(run.get("stagger_seconds", 5))
    now = now or datetime.now(UTC)
    fns = {"collect": collect_job, "detect": detect_job, "report": report_job, "retention": retention_job,
           "backup": backup_job, "content": content_job, "content_metrics": content_metrics_job, **(jobs or {})}

    sched = BlockingScheduler(
        executors={"default": ThreadPoolExecutor(max_workers=1)},
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600},
        timezone=ZoneInfo(tz),
    )
    planned: list[PlannedJob] = []
    if sources is None:
        sources = load_sources()
    slot = 0
    for cfg in sorted(sources, key=lambda c: c.id):
        when = cfg.schedule or settings.default_schedule
        if not cfg.enabled:
            continue
        if cfg.missing_keys():
            planned.append(PlannedJob(cfg.id, "collect", when, None, f"skipped: needs {', '.join(cfg.missing_keys())}"))
            continue
        try:
            trigger = parse_schedule(when, tz)
        except ScheduleError as e:
            planned.append(PlannedJob(cfg.id, "collect", when, None, f"skipped: {e}"))
            continue
        kw = {}
        stale = last_ok is not None and (cfg.id not in last_ok or now - last_ok[cfg.id] > timedelta(hours=20))
        if first and (is_interval(when) or stale):
            kw["next_run_time"] = now + timedelta(seconds=stagger * slot)
            slot += 1
        job = sched.add_job(fns["collect"], trigger, args=[cfg], id=f"collect:{cfg.id}", name=cfg.id, **kw)
        planned.append(PlannedJob(cfg.id, "collect", when, _next(job, trigger, now)))

    for kind in ("detect", "report", "content", "content_metrics", "retention", "backup"):
        when = run.get(kind)
        if not when:
            continue
        trigger = parse_schedule(when, tz)
        kw = {}
        if first and kind == "detect" and is_interval(when):
            kw["next_run_time"] = now + timedelta(seconds=stagger * slot + 1)     # after the first collections
        job = sched.add_job(fns[kind], trigger, id=kind, name=kind, **kw)
        planned.append(PlannedJob(kind, kind, when, _next(job, trigger, now)))
    return sched, planned


def _next(job, trigger, now: datetime) -> datetime | None:
    nrt = getattr(job, "next_run_time", None)
    if nrt is not None:
        return nrt
    return trigger.get_next_fire_time(None, now.astimezone(trigger.timezone))


def plan(settings: Settings | None = None) -> list[PlannedJob]:
    return build_scheduler(settings)[1]


def last_successes(db) -> dict[str, datetime]:
    rows = db.query("SELECT source, max(started_at) AS t FROM source_runs WHERE status = 'ok' GROUP BY source")
    return {r["source"]: r["t"] for r in rows}
