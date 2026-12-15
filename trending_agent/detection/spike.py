"""
trending_agent/detection/spike.py

Robust z-score for one term's series.

Series layout (oldest -> newest) ends with the bucket that is still filling:

    [... history ..., last complete bucket, current partial bucket]

    current  = max(last complete bucket, projected partial bucket)
    history  = the `history_buckets` complete buckets before the last complete one

The partial bucket is projected to a full one once at least `min_fraction` of it
has passed (capped at `max_factor`x). Terms without enough history are not judged
(returns None) so a source that started yesterday can't make everything a "spike".
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from trending_agent.detection.baseline import Baseline, compute_baseline, robust_z
from trending_agent.detection.timeseries import SIZES, floor


@dataclass
class Evaluation:
    size: str
    current: float
    z: float
    baseline: Baseline
    series: list[float]          # complete buckets + projected partial bucket (for velocity)
    projected: bool


def bucket_progress(as_of: datetime, size: str) -> float:
    """Fraction (0..1) of the current bucket that has elapsed."""
    as_of = as_of.astimezone(UTC)
    return min(max((as_of - floor(as_of, size)) / SIZES[size], 0.0), 1.0)


def evaluate_series(
    values: Sequence[float],
    as_of: datetime,
    size: str,
    history_buckets: int = 28,
    min_history: int = 7,
    first_valid: int = 0,
    min_fraction: float = 0.25,
    max_factor: float = 4.0,
) -> Evaluation | None:
    """z-score of the newest data against the term's own history, or None if there isn't enough history."""
    if len(values) < 3:
        return None
    frac = bucket_progress(as_of, size)
    partial = float(values[-1])
    complete = [float(v) for v in values[:-1]]
    last_complete = complete[-1]

    projected = frac >= min_fraction
    proj_value = partial / max(frac, 1.0 / max_factor) if projected else 0.0
    current = max(last_complete, proj_value) if projected else last_complete

    end = len(complete) - 1                              # history stops before the last complete bucket
    start = max(first_valid, end - history_buckets, 0)
    history = complete[start:end]
    if len(history) < min_history:
        return None

    base = compute_baseline(history)
    series = complete + ([proj_value] if projected else [])
    return Evaluation(size=size, current=current, z=robust_z(current, base), baseline=base,
                      series=series, projected=projected)
