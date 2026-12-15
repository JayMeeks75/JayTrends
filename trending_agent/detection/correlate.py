"""
trending_agent/detection/correlate.py

Cross-category confirmation: a trend is real when it shows up in 2+ unrelated
source categories (news AND social, search AND developer ...), not just one feed.

A category "shows" the term when its own series is above its own baseline
(softer z than the main spike test) and has a few mentions right now.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from trending_agent.detection.spike import evaluate_series


@dataclass
class Confirmation:
    categories: list[str] = field(default_factory=list)   # categories showing the term
    z_by_category: dict[str, float] = field(default_factory=dict)
    min_categories: int = 2

    @property
    def count(self) -> int:
        return len(self.categories)

    @property
    def confirmed(self) -> bool:
        return self.count >= self.min_categories


def confirm(
    by_category: Mapping[str, Sequence[float]],
    as_of: datetime,
    size: str,
    history_buckets: int = 28,
    first_valid: int = 0,
    min_categories: int = 2,
    z_min: float = 2.0,
    min_count: float = 2.0,
    min_fraction: float = 0.25,
    max_factor: float = 4.0,
) -> Confirmation:
    """`by_category` maps category -> series aligned like the main series."""
    out = Confirmation(min_categories=min_categories)
    for cat, values in by_category.items():
        ev = evaluate_series(values, as_of, size, history_buckets, min_history=1,
                             first_valid=first_valid, min_fraction=min_fraction, max_factor=max_factor)
        if ev is None:
            continue
        out.z_by_category[cat] = round(ev.z, 2)
        if ev.z >= z_min and ev.current >= min_count:
            out.categories.append(cat)
    out.categories.sort()
    return out
