"""
trending_agent/detection/timeseries.py

Per-term counts in 1h / 1d buckets.

Write side (called by the collection runner after extraction):
    obs = build_observations(signals, terms_per_signal, "1h")   # -> list[TermObservation]
    db.upsert_term_obs(obs, bucket_size="1h")

Read side (detection):
    series = load_series(db, "gpt 5", "1d", buckets=29)          # oldest -> newest, zeros filled
    matrix = load_matrix(db, "1d", buckets=29, min_total=5)       # {term_id: [counts...]}

Bucket time: published_at when it is within 48h of fetch (accurate for news),
otherwise fetched_at (old items re-surfacing count as "now").
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core.models import Signal, TermObservation

if TYPE_CHECKING:
    from trending_agent.extraction.pipeline import ExtractedTerm
    from trending_agent.storage.db import Database

SIZES = {"1h": timedelta(hours=1), "1d": timedelta(days=1)}
PUBLISHED_WINDOW = timedelta(hours=48)


def floor(dt: datetime, size: str) -> datetime:
    dt = dt.astimezone(UTC)
    if size == "1h":
        return dt.replace(minute=0, second=0, microsecond=0)
    if size == "1d":
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    raise ValueError(f"bucket size must be one of {list(SIZES)}")


def signal_time(s: Signal) -> datetime:
    if s.published_at and timedelta(0) <= s.fetched_at - s.published_at <= PUBLISHED_WINDOW:
        return s.published_at
    return s.fetched_at


def build_observations(signals: Sequence[Signal], terms: Sequence[Sequence[ExtractedTerm]],
                       size: str = "1h") -> list[TermObservation]:
    """Aggregate (term, source, bucket) counts. Each term counts once per signal."""
    if len(signals) != len(terms):
        raise ValueError("signals and terms must be the same length")
    agg: dict[tuple[str, str, datetime], list] = defaultdict(lambda: [0, 0.0, []])
    for s, ts in zip(signals, terms, strict=False):
        b = floor(signal_time(s), size)
        for t in ts:
            cell = agg[(t.term_id, s.source, b)]
            cell[0] += 1
            cell[1] += t.weight
            if len(cell[2]) < 10:
                cell[2].append(s.id)
    return [TermObservation(term_id=k[0], source=k[1], bucket_start=k[2], count=v[0],
                            weighted_count=round(v[1], 3), sample_signal_ids=v[2])
            for k, v in agg.items()]


def bucket_starts(size: str, buckets: int, end: datetime | None = None) -> list[datetime]:
    """The last `buckets` bucket starts, oldest first, ending with the current bucket."""
    last = floor(end or datetime.now(UTC), size)
    step = SIZES[size]
    return [last - step * i for i in range(buckets - 1, -1, -1)]


def load_series(db: Database, term_id: str, size: str = "1d", buckets: int = 29,
                end: datetime | None = None, weighted: bool = False) -> list[float]:
    starts = bucket_starts(size, buckets, end)
    rows = db.term_series(term_id, size, since=starts[0])
    col = "weighted_count" if weighted else "count"
    by = {floor(r["bucket_start"], size): float(r[col]) for r in rows}
    return [by.get(b, 0.0) for b in starts]


def load_matrix(db: Database, size: str = "1d", buckets: int = 29, min_total: int = 5,
                end: datetime | None = None, weighted: bool = False) -> tuple[list[datetime], dict[str, list[float]]]:
    """All terms with at least `min_total` mentions in the window -> dense series."""
    starts = bucket_starts(size, buckets, end)
    col = "weighted_count" if weighted else "count"
    rows = db.query(
        f"""
        WITH w AS (
            SELECT term_id, bucket_start, sum({col}) AS c
            FROM term_obs WHERE bucket_size = ? AND bucket_start >= ? AND bucket_start <= ?
            GROUP BY term_id, bucket_start
        )
        SELECT w.term_id, w.bucket_start, w.c FROM w
        JOIN (SELECT term_id FROM w GROUP BY term_id HAVING sum(c) >= ?) keep USING (term_id)
        """,
        [size, starts[0], starts[-1], min_total],
    )
    index = {b: i for i, b in enumerate(starts)}
    matrix: dict[str, list[float]] = {}
    for r in rows:
        series = matrix.setdefault(r["term_id"], [0.0] * len(starts))
        i = index.get(floor(r["bucket_start"], size))
        if i is not None:
            series[i] = float(r["c"])
    return starts, matrix


def load_source_matrix(db: Database, size: str = "1d", buckets: int = 30, min_total: int = 5,
                       end: datetime | None = None) -> tuple[list[datetime], dict[str, dict[str, list[float]]]]:
    """term_id -> source -> dense series, for terms with at least `min_total` mentions in the window."""
    starts = bucket_starts(size, buckets, end)
    rows = db.query(
        """
        WITH w AS (
            SELECT term_id, source, bucket_start, sum(count) AS c
            FROM term_obs WHERE bucket_size = ? AND bucket_start >= ? AND bucket_start <= ?
            GROUP BY term_id, source, bucket_start
        )
        SELECT w.term_id, w.source, w.bucket_start, w.c FROM w
        JOIN (SELECT term_id FROM w GROUP BY term_id HAVING sum(c) >= ?) keep USING (term_id)
        """,
        [size, starts[0], starts[-1], min_total],
    )
    index = {b: i for i, b in enumerate(starts)}
    out: dict[str, dict[str, list[float]]] = {}
    for r in rows:
        i = index.get(floor(r["bucket_start"], size))
        if i is None:
            continue
        per_source = out.setdefault(r["term_id"], {})
        per_source.setdefault(r["source"], [0.0] * len(starts))[i] = float(r["c"])
    return starts, out


def source_data_starts(db: Database, size: str = "1d") -> dict[str, datetime]:
    """First bucket with data for each source (when we started watching it)."""
    rows = db.query("SELECT source, min(bucket_start) AS first FROM term_obs WHERE bucket_size = ? GROUP BY source",
                    [size])
    return {r["source"]: floor(r["first"], size) for r in rows}


def source_categories(db: Database) -> dict[str, str]:
    """source -> category, taken from stored signals."""
    rows = db.query("SELECT source, any_value(category) AS category FROM signals GROUP BY source")
    return {r["source"]: r["category"] for r in rows}
