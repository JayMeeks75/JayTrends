"""
trending_agent/detection/emergence.py

New-term rule: a term with no history that appears in `min_sources` or more
different sources within the last 24 hours is a candidate even though it has no
baseline to compare against.

Only sources watched for at least `warmup_days` count: a feed that began collecting
today would make every term it carries look new. The rule is therefore off until the
database holds `warmup_days` of history.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from trending_agent.storage.db import Database


@dataclass
class NewTerm:
    term_id: str
    sources: int
    count: int
    first_seen: datetime


def history_span_days(db: Database, as_of: datetime | None = None) -> float:
    """Days between the oldest hourly observation and `as_of`."""
    as_of = as_of or datetime.now(UTC)
    first = db.scalar("SELECT min(bucket_start) FROM term_obs WHERE bucket_size = '1h'")
    if first is None:
        return 0.0
    return max((as_of - first).total_seconds() / 86400, 0.0)


def find_new_terms(
    db: Database,
    as_of: datetime | None = None,
    min_sources: int = 3,
    min_count: int = 5,
    window_hours: int = 24,
    warmup_days: float = 3.0,
) -> list[NewTerm]:
    as_of = as_of or datetime.now(UTC)
    if history_span_days(db, as_of) < warmup_days:
        return []
    cutoff = as_of - timedelta(hours=window_hours)
    rows = db.query(
        """
        WITH sf AS (          -- sources we have been watching long enough
            SELECT source FROM term_obs WHERE bucket_size = '1h'
            GROUP BY source HAVING min(bucket_start) <= ?
        ),
        tf AS (               -- terms first seen inside the window, on any source
            SELECT term_id, min(bucket_start) AS first_seen FROM term_obs WHERE bucket_size = '1h'
            GROUP BY term_id HAVING min(bucket_start) >= ?
        )
        SELECT o.term_id, count(DISTINCT o.source) AS n_sources, sum(o.count) AS total,
               any_value(tf.first_seen) AS first_seen
        FROM term_obs o JOIN tf USING (term_id) JOIN sf USING (source)
        WHERE o.bucket_size = '1h' AND o.bucket_start <= ?
        GROUP BY o.term_id
        HAVING count(DISTINCT o.source) >= ? AND sum(o.count) >= ?
        ORDER BY n_sources DESC, total DESC
        """,
        [as_of - timedelta(days=warmup_days), cutoff, as_of, min_sources, min_count],
    )
    return [NewTerm(r["term_id"], int(r["n_sources"]), int(r["total"]), r["first_seen"]) for r in rows]
