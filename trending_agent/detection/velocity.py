"""
trending_agent/detection/velocity.py

How fast a term is climbing, from EWMA-smoothed counts.

    velocity(series)        # slope of the smoothed last 6 buckets, mentions per bucket
    acceleration(series)    # velocity now minus velocity 3 buckets ago
    decline_streak(series)  # consecutive trailing buckets where the smoothed level fell
"""
from __future__ import annotations

from collections.abc import Sequence


def ewma(values: Sequence[float], alpha: float = 0.5) -> list[float]:
    out: list[float] = []
    for v in values:
        out.append(float(v) if not out else alpha * v + (1 - alpha) * out[-1])
    return out


def slope(values: Sequence[float]) -> float:
    """Least-squares slope per step."""
    n = len(values)
    if n < 2:
        return 0.0
    mean_x = (n - 1) / 2
    mean_y = sum(values) / n
    den = sum((i - mean_x) ** 2 for i in range(n))
    return sum((i - mean_x) * (v - mean_y) for i, v in enumerate(values)) / den


def velocity(series: Sequence[float], window: int = 6, alpha: float = 0.5) -> float:
    """Slope of the EWMA over the last `window` buckets (smoothing is warmed up on the full series)."""
    return slope(ewma(series, alpha)[-window:])


def acceleration(series: Sequence[float], window: int = 6, alpha: float = 0.5, lag: int = 3) -> float:
    if len(series) <= lag + 1:
        return 0.0
    return velocity(series, window, alpha) - velocity(series[:-lag], window, alpha)


def level(series: Sequence[float], alpha: float = 0.5) -> float:
    """Current smoothed level."""
    s = ewma(series, alpha)
    return s[-1] if s else 0.0


def decline_streak(series: Sequence[float], alpha: float = 0.5) -> int:
    s = ewma(series, alpha)
    n = 0
    for i in range(len(s) - 1, 0, -1):
        if s[i] < s[i - 1] - 1e-9:
            n += 1
        else:
            break
    return n
