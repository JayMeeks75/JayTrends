"""
trending_agent/storage/retention.py

Keeps the data folder from growing forever. Defaults follow the spec: raw copies
90 days, aggregates (daily term counts, trends, trend history) kept indefinitely.

    from trending_agent.storage.retention import run_retention
    report = run_retention(db, dry_run=True)       # what would be deleted
    report = run_retention(db)                     # delete

settings.yaml:
    raw_retention_days: 90         # data/raw/<source>/<day>.jsonl.gz
    retention:
      signals_days: 180            # individual items (titles, links); counts stay
      hourly_days: 60              # hourly term counts; daily counts stay forever
      runs_days: 180               # source_runs rows (health history)
      log_days: 30                 # rotated log files
      vacuum: true                 # reclaim disk space after deleting

0 for any value means "keep forever". Run with `trend cleanup` or nightly by `trend run`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from trending_agent.core.config import Settings, get_settings
from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

DEFAULTS = {"signals_days": 180, "hourly_days": 60, "runs_days": 180, "log_days": 30, "vacuum": True}


@dataclass
class RetentionReport:
    dry_run: bool
    raw_files: int = 0
    raw_bytes: int = 0
    signals: int = 0
    hourly_rows: int = 0
    runs: int = 0
    logs: int = 0
    db_bytes_before: int = 0
    db_bytes_after: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def total_rows(self) -> int:
        return self.signals + self.hourly_rows + self.runs


def retention_config(settings: Settings) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(getattr(settings, "retention", None) or {})
    cfg["raw_days"] = int(settings.raw_retention_days)
    return cfg


def _size(path: Path) -> int:
    total = 0
    for p in (path, Path(str(path) + ".wal")):
        if p.exists():
            total += p.stat().st_size
    return total


def run_retention(db: Database, settings: Settings | None = None, dry_run: bool = False,
                  now: datetime | None = None) -> RetentionReport:
    settings = settings or get_settings()
    cfg = retention_config(settings)
    now = now or datetime.now(UTC)
    rep = RetentionReport(dry_run=dry_run)
    db_path = Path(str(db.path)) if not isinstance(db.path, str) else None
    rep.db_bytes_before = _size(db_path) if db_path else 0

    # raw files
    from trending_agent.storage.raw_store import RawStore
    raw = RawStore(settings.paths.raw_dir)
    if cfg["raw_days"] > 0:
        cutoff_day = (now - timedelta(days=cfg["raw_days"])).date()
        old = []
        for p in Path(settings.paths.raw_dir).glob("*/*.jsonl.gz"):
            try:
                day = datetime.strptime(p.name[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            if day < cutoff_day:
                old.append(p)
        rep.raw_files = len(old)
        rep.raw_bytes = sum(p.stat().st_size for p in old)
        if not dry_run and old:
            raw.purge(older_than_days=cfg["raw_days"], today=now.date())

    # database rows
    plans = [
        ("signals", "signals_days", "DELETE FROM signals WHERE fetched_at < ?", "SELECT count(*) FROM signals WHERE fetched_at < ?"),
        ("hourly_rows", "hourly_days", "DELETE FROM term_obs WHERE bucket_size = '1h' AND bucket_start < ?",
         "SELECT count(*) FROM term_obs WHERE bucket_size = '1h' AND bucket_start < ?"),
        ("runs", "runs_days", "DELETE FROM source_runs WHERE started_at < ?", "SELECT count(*) FROM source_runs WHERE started_at < ?"),
    ]
    for attr, key, delete_sql, count_sql in plans:
        days = int(cfg.get(key) or 0)
        if days <= 0:
            continue
        cutoff = now - timedelta(days=days)
        n = int(db.scalar(count_sql, [cutoff]) or 0)
        setattr(rep, attr, n)
        if n and not dry_run:
            db.execute(delete_sql, [cutoff])

    # rotated logs (trending_agent.log.1, .2 ...); the live log is never touched
    log_days = int(cfg.get("log_days") or 0)
    if log_days > 0:
        cutoff_ts = (now - timedelta(days=log_days)).timestamp()
        old_logs = [p for p in Path(settings.paths.logs_dir).glob("*.log.*") if p.stat().st_mtime < cutoff_ts]
        rep.logs = len(old_logs)
        if not dry_run:
            for p in old_logs:
                p.unlink(missing_ok=True)

    if not dry_run and rep.total_rows and cfg.get("vacuum", True):
        try:
            db.execute("CHECKPOINT")
        except Exception as e:  # noqa: BLE001 - never fail cleanup over a checkpoint
            rep.notes.append(f"checkpoint skipped: {e}")
    rep.db_bytes_after = _size(db_path) if db_path else 0
    if not dry_run:
        log.info("retention: %d raw files, %d signals, %d hourly rows, %d runs, %d logs removed",
                 rep.raw_files, rep.signals, rep.hourly_rows, rep.runs, rep.logs)
    return rep
