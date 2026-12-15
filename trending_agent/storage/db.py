"""
trending_agent/storage/db.py

DuckDB/SQLite access (Postgres in Phase 3).

DuckDB  (data/db/trending.duckdb) - signals, terms, term_obs, trends, runs
SQLite  (data/db/state.sqlite)    - small key/value state: cursors, last-run times

    from trending_agent.storage.db import get_db, get_state

    db = get_db()                              # opens + applies migrations once
    new = db.insert_signals(signals)           # skips ids already stored
    db.record_run(result, new_count=new)       # CollectResult from BaseCollector.run()
    rows = db.query("SELECT source, count(*) n FROM signals GROUP BY 1")

    state = get_state()
    state.set("reddit:after", "t3_abc")
    state.get("reddit:after")

DuckDB allows one writing process at a time. Run the scheduler OR a manual
`trend collect`, not both against the same file.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

import duckdb

from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Signal, TermObservation, Trend
from trending_agent.processing.dedupe import canonical_url, signal_text, simhash, tokens

log = get_logger(__name__)
MIGRATIONS_DIR = Path(__file__).parent / "migrations"
BATCH = 500


class DatabaseLocked(RuntimeError):
    """Another process (usually `trend run`) has the DuckDB file open."""


def _j(v: Any) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)


def _chunks(seq: Sequence, n: int = BATCH) -> Iterable[Sequence]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _bulk(con: Any, table: str, rows: Sequence[Sequence[Any]], suffix: str = "", per_statement: int = 200) -> None:
    """INSERT many rows with one multi-row statement per chunk (about 50x faster than executemany in DuckDB).

    Rows within one call must not repeat a conflict key when `suffix` is DO UPDATE.
    """
    if not rows:
        return
    one = "(" + ",".join("?" * len(rows[0])) + ")"
    for chunk in _chunks(rows, per_statement):
        sql = f"INSERT INTO {table} VALUES " + ",".join([one] * len(chunk)) + (" " + suffix if suffix else "")
        con.execute(sql, [x for r in chunk for x in r])


class Database:
    def __init__(self, path: Path | str | None = None, read_only: bool = False) -> None:
        if path is None:
            from trending_agent.core.config import get_settings
            path = get_settings().paths.db_path
        self.path = Path(path) if str(path) != ":memory:" else path
        if isinstance(self.path, Path):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.con = duckdb.connect(str(self.path), read_only=read_only)
        except duckdb.IOException as e:
            if "lock" in str(e).lower():
                raise DatabaseLocked(
                    f"{self.path} is in use by another process. Only one Uncle Jay Knows command can write at a "
                    "time: stop `trend run` (Ctrl+C) or wait for the other command to finish.") from e
            raise
        self.con.execute("SET TimeZone = 'UTC'")  # timestamps come back in UTC
        self._lock = threading.RLock()
        if not read_only:
            self.migrate()

    # ------------------------------------------------------------ migrations
    def migrate(self) -> list[str]:
        """Apply migrations/*.sql not yet recorded. Returns applied file names."""
        with self._lock:
            self.con.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version VARCHAR PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL)"
            )
            done = {r[0] for r in self.con.execute("SELECT version FROM schema_migrations").fetchall()}
            applied = []
            for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
                if f.name in done:
                    continue
                self.con.execute("BEGIN")
                try:
                    self.con.execute(f.read_text(encoding="utf-8"))
                    self.con.execute("INSERT INTO schema_migrations VALUES (?, ?)",
                                     [f.name, datetime.now(UTC)])
                    self.con.execute("COMMIT")
                except Exception:
                    self.con.execute("ROLLBACK")
                    log.error("migration %s failed", f.name)
                    raise
                applied.append(f.name)
                log.info("applied migration %s", f.name)
            return applied

    # ---------------------------------------------------------------- query
    def query(self, sql: str, params: Sequence[Any] | dict | None = None) -> list[dict[str, Any]]:
        """Run SQL, return rows as dicts."""
        with self._lock:
            cur = self.con.execute(sql, params or [])
            if cur.description is None:
                return []
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]

    def scalar(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        with self._lock:
            row = self.con.execute(sql, params or []).fetchone()
            return row[0] if row else None

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> None:
        with self._lock:
            self.con.execute(sql, params or [])

    # -------------------------------------------------------------- signals
    def insert_signals(self, signals: Iterable[Signal]) -> int:
        """Insert signals; existing ids are left alone. Returns number newly stored."""
        rows = []
        for s in signals:
            text = signal_text(s)
            h = simhash(text) if len(tokens(text)) >= 8 else None
            rows.append([
                s.id, s.source, s.category, s.fetched_at, s.published_at, s.title, s.text, s.url,
                canonical_url(s.url) or None, h, s.lang, s.region, _j(s.metrics), s.raw_ref or None,
            ])
        if not rows:
            return 0
        with self._lock:
            before = self.scalar("SELECT count(*) FROM signals")
            self.con.execute("BEGIN")
            try:
                _bulk(self.con, "signals", rows, "ON CONFLICT (id) DO NOTHING", per_statement=100)
                self.con.execute("COMMIT")
            except Exception:
                self.con.execute("ROLLBACK")
                raise
            return self.scalar("SELECT count(*) FROM signals") - before

    def recent_fingerprints(self, days: int = 3) -> list[tuple[str, str | None, int | None]]:
        """(id, canonical_url, simhash) for the dedupe preload."""
        since = datetime.now(UTC) - timedelta(days=days)
        with self._lock:
            return self.con.execute(
                "SELECT id, canonical_url, simhash FROM signals WHERE fetched_at >= ?", [since]
            ).fetchall()

    def signals_since(self, since: datetime, source: str | None = None, limit: int | None = None) -> list[dict]:
        sql = "SELECT * FROM signals WHERE fetched_at >= ?"
        params: list[Any] = [since]
        if source:
            sql += " AND source = ?"
            params.append(source)
        sql += " ORDER BY fetched_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.query(sql, params)

    # ---------------------------------------------------------------- terms
    def upsert_terms(self, terms: Iterable[tuple[str, str, str]], seen_at: datetime | None = None) -> None:
        """terms: (term_id, label, kind). Updates last_seen for existing ones."""
        now = seen_at or datetime.now(UTC)
        unique: dict[str, list] = {}
        for tid, label, kind in terms:
            unique.setdefault(tid, [tid, label, kind, now, now])
        rows = list(unique.values())
        if not rows:
            return
        with self._lock:
            _bulk(self.con, "terms", rows,
                  "ON CONFLICT (term_id) DO UPDATE SET last_seen = greatest(terms.last_seen, excluded.last_seen)")

    def upsert_term_obs(self, obs: Iterable[TermObservation], bucket_size: str = "1h") -> int:
        """Add counts into existing buckets (so repeated runs in one hour accumulate)."""
        merged: dict[tuple, list] = {}
        for o in obs:
            key = (o.term_id, o.source, o.bucket_start)
            row = merged.get(key)
            if row is None:
                merged[key] = [o.term_id, o.source, bucket_size, o.bucket_start, o.count, o.weighted_count,
                               list(o.sample_signal_ids[:10])]
            else:
                row[4] += o.count
                row[5] += o.weighted_count
                row[6] = (row[6] + [x for x in o.sample_signal_ids if x not in row[6]])[:10]
        rows = [r[:6] + [_j(r[6])] for r in merged.values()]
        if not rows:
            return 0
        with self._lock:
            self.con.execute("BEGIN")
            try:
                _bulk(self.con, "term_obs", rows,
                      "ON CONFLICT (term_id, source, bucket_size, bucket_start) DO UPDATE SET "
                      "count = term_obs.count + excluded.count, "
                      "weighted_count = term_obs.weighted_count + excluded.weighted_count", per_statement=400)
                self.con.execute("COMMIT")
            except Exception:
                self.con.execute("ROLLBACK")
                raise
        return len(rows)

    def term_series(self, term_id: str, bucket_size: str = "1d", since: datetime | None = None,
                    source: str | None = None) -> list[dict]:
        """Time series for one term (summed across sources unless source given)."""
        since = since or datetime.now(UTC) - timedelta(days=60)
        sql = ("SELECT bucket_start, sum(count) AS count, sum(weighted_count) AS weighted_count, "
               "count(DISTINCT source) AS sources FROM term_obs "
               "WHERE term_id = ? AND bucket_size = ? AND bucket_start >= ?")
        params: list[Any] = [term_id, bucket_size, since]
        if source:
            sql += " AND source = ?"
            params.append(source)
        sql += " GROUP BY bucket_start ORDER BY bucket_start"
        return self.query(sql, params)

    # --------------------------------------------------------------- trends
    def upsert_trends(self, trends: Iterable[Trend], snapshot: bool = True) -> int:
        now = datetime.now(UTC)
        trends = list(trends)
        if not trends:
            return 0
        rows = [[t.trend_id, t.label, _j(t.terms), t.first_seen, t.last_seen, t.lifecycle_stage,
                 t.score, t.max_z, t.velocity, _j(t.sources), _j(t.categories), _j(t.regions),
                 t.summary, _j(t.evidence_urls), now] for t in trends]
        cols = ["label", "terms", "last_seen", "lifecycle_stage", "score", "max_z", "velocity",
                "sources", "categories", "regions", "summary", "evidence_urls", "updated_at"]
        set_sql = ", ".join(f"{c} = excluded.{c}" for c in cols)
        with self._lock:
            self.con.execute("BEGIN")
            try:
                self.con.executemany(
                    f"INSERT INTO trends VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    f"ON CONFLICT (trend_id) DO UPDATE SET {set_sql}", rows)
                self.con.executemany(
                    "INSERT INTO trend_meta VALUES (?,?,?,?,?,?) ON CONFLICT (trend_id) DO UPDATE SET "
                    "detector = excluded.detector, provisional = excluded.provisional, forecast = excluded.forecast, "
                    "signals = excluded.signals, updated_at = excluded.updated_at",
                    [[t.trend_id, t.detector, t.provisional, _j(t.forecast), _j(t.signals), now] for t in trends])
                if snapshot:
                    self.con.executemany(
                        "INSERT INTO trend_history VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                        [[t.trend_id, now, t.score, t.lifecycle_stage] for t in trends])
                self.con.execute("COMMIT")
            except Exception:
                self.con.execute("ROLLBACK")
                raise
        return len(rows)

    def top_trends(self, n: int = 25, min_score: float = 0.0, stage: str | None = None) -> list[dict]:
        sql = ("SELECT t.*, m.detector, m.provisional, m.forecast, m.signals FROM trends t "
               "LEFT JOIN trend_meta m USING (trend_id) WHERE t.score >= ?")
        params: list[Any] = [min_score]
        if stage:
            sql += " AND t.lifecycle_stage = ?"
            params.append(stage)
        sql += f" ORDER BY t.score DESC LIMIT {int(n)}"
        rows = self.query(sql, params)
        for r in rows:
            for k in ("terms", "sources", "categories", "regions", "evidence_urls", "forecast", "signals"):
                if isinstance(r.get(k), str):
                    r[k] = json.loads(r[k])
            r["detector"] = r.get("detector") or "spike"
            r["provisional"] = bool(r.get("provisional"))
            r["forecast"] = r.get("forecast") or {}
            r["signals"] = r.get("signals") or {}
        return rows

    # ----------------------------------------------------------------- runs
    def record_run(self, result: Any, new_count: int = 0) -> None:
        """Store a CollectResult (from BaseCollector.run())."""
        with self._lock:
            self.con.execute(
                "INSERT INTO source_runs (source, category, started_at, elapsed_s, status, error, "
                "signal_count, new_count, requests) VALUES (?,?,?,?,?,?,?,?,?)",
                [result.source, result.category, result.started_at, result.elapsed, result.status,
                 result.error or None, result.count, new_count, result.requests],
            )

    def source_health(self, days: int = 7) -> list[dict]:
        since = datetime.now(UTC) - timedelta(days=days)
        return self.query(
            """
            SELECT source,
                   max(started_at) FILTER (WHERE status = 'ok') AS last_ok,
                   arg_max(status, started_at)                  AS last_status,
                   arg_max(error, started_at)                   AS last_error,
                   count(*)                                     AS runs,
                   round(avg(CASE WHEN status = 'error' THEN 1 ELSE 0 END) * 100, 1) AS error_pct,
                   sum(new_count)                               AS new_signals
            FROM source_runs WHERE started_at >= ?
            GROUP BY source ORDER BY source
            """,
            [since],
        )

    # ---------------------------------------------------------------- admin
    def stats(self) -> dict[str, int]:
        tables = ["signals", "terms", "term_obs", "trends", "trend_history", "source_runs"]
        return {t: self.scalar(f"SELECT count(*) FROM {t}") for t in tables}

    def close(self) -> None:
        with self._lock:
            self.con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class StateStore:
    """Tiny SQLite key/value store for cursors and last-run times. JSON values."""

    def __init__(self, path: Path | str | None = None) -> None:
        if path is None:
            from trending_agent.core.config import get_settings
            path = get_settings().paths.state_db
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        self._lock = threading.Lock()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self.con.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self.con.execute(
                "INSERT INTO kv VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (key, _j(value), datetime.now(UTC).isoformat()),
            )

    def delete(self, key: str) -> None:
        with self._lock:
            self.con.execute("DELETE FROM kv WHERE key = ?", (key,))

    def keys(self, prefix: str = "") -> list[str]:
        with self._lock:
            return [r[0] for r in self.con.execute(
                "SELECT key FROM kv WHERE key LIKE ? ORDER BY key", (prefix + "%",))]

    def close(self) -> None:
        self.con.close()


_db: Database | None = None
_state: StateStore | None = None
_glock = threading.Lock()


def get_db() -> Database:
    global _db
    with _glock:
        if _db is None:
            _db = Database()
        return _db


def get_state() -> StateStore:
    global _state
    with _glock:
        if _state is None:
            _state = StateStore()
        return _state
