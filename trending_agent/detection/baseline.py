"""
trending_agent/detection/baseline.py

Rolling median + MAD (median absolute deviation): a baseline that one earlier
spike can't distort, unlike mean + standard deviation.

    b = compute_baseline([3, 4, 2, 5, 3, 4])
    robust_z(20, b)         # how many "normal wobbles" above usual

    z = (value - median) / (1.4826 * max(MAD, 1))
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

MAD_SCALE = 1.4826      # makes MAD comparable to a standard deviation for normal data
MIN_SPREAD = 1.0        # count data: never let the spread shrink below one mention


@dataclass(frozen=True)
class Baseline:
    median: float
    mad: float
    n: int

    @property
    def spread(self) -> float:
        return max(self.mad, MIN_SPREAD)

    @property
    def sigma(self) -> float:
        return MAD_SCALE * self.spread


def compute_baseline(history: Sequence[float]) -> Baseline:
    """Median and MAD of past buckets (zeros included: a quiet bucket is data)."""
    if not history:
        return Baseline(0.0, 0.0, 0)
    m = median(history)
    return Baseline(float(m), float(median(abs(x - m) for x in history)), len(history))


def robust_z(value: float, baseline: Baseline) -> float:
    return (value - baseline.median) / baseline.sigma
