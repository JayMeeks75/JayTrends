"""
trending_agent/storage/backup.py

Consistent backups of the database and state store, taken from inside the process that
holds the database (so they work while `trend run` is running: it backs up nightly).

    from trending_agent.storage.backup import run_backup
    path = run_backup(db)          # data/backups/trending-2026-11-28_0345.zip, keeps the newest 14

settings.yaml:
    run:
      backup: "daily 03:45"        # "" to turn off
    backup:
      dir: data/backups            # put this on another drive/cloud folder for real safety
      keep: 14

Restore: stop everything, unzip into data/db/ (overwrite), start again.
Raw files and reports are not included (they can be re-created or are small).
"""
from __future__ import annotations

import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from trending_agent.core.config import ROOT, Settings, get_settings
from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)
DEFAULTS = {"dir": "data/backups", "keep": 14}


def backup_settings(settings: Settings | None = None) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(getattr(settings or get_settings(), "backup", None) or {})
    d = Path(cfg["dir"])
    cfg["dir"] = d if d.is_absolute() else ROOT / d
    return cfg


def run_backup(db: Database, settings: Settings | None = None, keep: int | None = None,
               dest_dir: Path | str | None = None, now: datetime | None = None) -> Path:
    settings = settings or get_settings()
    cfg = backup_settings(settings)
    dest = Path(dest_dir) if dest_dir else Path(cfg["dir"])
    keep = int(keep if keep is not None else cfg["keep"])
    dest.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M")
    out = dest / f"trending-{stamp}.zip"
    db_path = Path(str(db.path))
    state_path = Path(settings.paths.state_db)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_state = Path(tmp) / state_path.name
        if state_path.exists():                       # SQLite's own online backup: safe while in use
            src = sqlite3.connect(str(state_path))
            dst = sqlite3.connect(str(tmp_state))
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
        # Copy the database through DuckDB itself. Reading the open file directly fails on Windows,
        # where DuckDB holds a lock on it (PermissionError).
        tmp_db = Path(tmp) / db_path.name
        with db._lock:                                # no writes from this process while copying
            src_name = db.con.execute("SELECT current_database()").fetchone()[0]
            db.con.execute(f"ATTACH '{str(tmp_db).replace(chr(39), chr(39) * 2)}' AS _backup")
            try:
                db.con.execute(f'COPY FROM DATABASE "{src_name}" TO _backup')
            finally:
                db.con.execute("DETACH _backup")
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(tmp_db, db_path.name)
            if tmp_state.exists():
                zf.write(tmp_state, state_path.name)
            zf.writestr("RESTORE.txt", "Stop Uncle Jay Knows, extract these files into data/db/ (overwrite), "
                                       "then start it again.\n")

    old = sorted(dest.glob("trending-*.zip"))
    for p in old[:-keep] if keep > 0 else []:
        p.unlink(missing_ok=True)
    log.info("backup written: %s (%.1f MB)", out, out.stat().st_size / 1e6)
    return out
