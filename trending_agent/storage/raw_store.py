"""
trending_agent/storage/raw_store.py

gz JSONL per source per day:  data/raw/<source>/<YYYY-MM-DD>.jsonl.gz

Raw API responses are kept so the pipeline can be re-run after a bug fix
without re-fetching. Each line: {"fetched_at": "...", "data": {...}}.

    from trending_agent.storage.raw_store import RawStore
    raw = RawStore()                                # uses settings.paths.raw_dir
    refs = raw.write("hackernews", items)           # -> ["hackernews/2026-11-27.jsonl.gz:41", ...]
    item = raw.get(refs[0])                         # one record back
    for rec in raw.read("hackernews", "2026-11-27"): ...
    raw.purge(older_than_days=90)

Appending a new gzip member per write is valid gzip; gzip.open reads them all.
"""
from __future__ import annotations

import gzip
import json
import re
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9_\-]")
_REF = re.compile(r"^(?P<source>[A-Za-z0-9_\-]+)/(?P<day>\d{4}-\d{2}-\d{2})\.jsonl\.gz:(?P<line>\d+)$")


def _default(o: Any) -> Any:
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, (set, tuple)):
        return list(o)
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    return str(o)


class RawStore:
    def __init__(self, base_dir: Path | str | None = None) -> None:
        if base_dir is None:
            from trending_agent.core.config import get_settings
            base_dir = get_settings().paths.raw_dir
        self.base = Path(base_dir)
        self.base.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._line_counts: dict[Path, int] = {}

    # ---------------------------------------------------------------- paths
    @staticmethod
    def _safe(source: str) -> str:
        s = _SAFE.sub("_", source.strip())
        if not s:
            raise ValueError("source name is empty")
        return s

    def path_for(self, source: str, day: date | str) -> Path:
        d = day if isinstance(day, str) else day.isoformat()
        return self.base / self._safe(source) / f"{d}.jsonl.gz"

    def _count_lines(self, path: Path) -> int:
        if path not in self._line_counts:
            n = 0
            if path.exists():
                with gzip.open(path, "rt", encoding="utf-8") as f:
                    for _ in f:
                        n += 1
            self._line_counts[path] = n
        return self._line_counts[path]

    # ---------------------------------------------------------------- write
    def write(self, source: str, items: Iterable[Any], when: datetime | None = None) -> list[str]:
        """Append items; return one raw_ref per item ('source/day.jsonl.gz:line')."""
        when = (when or datetime.now(UTC)).astimezone(UTC)
        items = list(items)
        if not items:
            return []
        path = self.path_for(source, when.date())
        stamp = when.isoformat()
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            start = self._count_lines(path)
            lines = [json.dumps({"fetched_at": stamp, "data": it}, default=_default, ensure_ascii=False)
                     for it in items]
            with gzip.open(path, "at", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self._line_counts[path] = start + len(lines)
        rel = f"{self._safe(source)}/{path.name}"
        return [f"{rel}:{start + i}" for i in range(len(lines))]

    # ----------------------------------------------------------------- read
    def read(self, source: str, day: date | str) -> Iterator[dict[str, Any]]:
        """Yield records for one source/day (skips corrupt lines)."""
        path = self.path_for(source, day)
        if not path.exists():
            return
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                for n, line in enumerate(f):
                    if not line.strip():
                        continue
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        log.warning("corrupt line %d in %s", n, path)
        except (EOFError, gzip.BadGzipFile, OSError) as e:  # truncated by a crash mid-write
            log.warning("stopped reading %s: %s", path, e)

    def get(self, raw_ref: str) -> dict[str, Any] | None:
        """One record by raw_ref, or None."""
        m = _REF.match(raw_ref or "")
        if not m:
            return None
        target = int(m["line"])
        for i, rec in enumerate(self.read(m["source"], m["day"])):
            if i == target:
                return rec
        return None

    def sources(self) -> list[str]:
        return sorted(p.name for p in self.base.iterdir() if p.is_dir())

    def days(self, source: str) -> list[str]:
        d = self.base / self._safe(source)
        return sorted(p.name.removesuffix(".jsonl.gz") for p in d.glob("*.jsonl.gz")) if d.exists() else []

    # ---------------------------------------------------------------- purge
    def purge(self, older_than_days: int = 90, today: date | None = None) -> list[Path]:
        """Delete day files older than N days. Returns removed paths."""
        cutoff = (today or datetime.now(UTC).date()) - timedelta(days=older_than_days)
        removed: list[Path] = []
        with self._lock:
            for path in self.base.glob("*/*.jsonl.gz"):
                try:
                    day = date.fromisoformat(path.name.removesuffix(".jsonl.gz"))
                except ValueError:
                    continue
                if day < cutoff:
                    path.unlink(missing_ok=True)
                    self._line_counts.pop(path, None)
                    removed.append(path)
            for d in self.base.iterdir():
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
        if removed:
            log.info("purged %d raw files older than %s", len(removed), cutoff)
        return removed

    def size_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.base.glob("*/*.jsonl.gz"))
