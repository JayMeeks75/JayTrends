"""
trending_agent/detection/lifecycle.py

Where a trend is in its life:

  fading   : smoothed level falling for `fade_buckets`+ buckets in a row
  rising   : still climbing, not slowing down, and shown by 3+ categories
  peaking  : level flat (or climbing but slowing) while still above normal
  emerging : new or just spiking, climbing, fewer than 3 categories

`rel_velocity` is climb per bucket as a fraction of the current level.
"""
from __future__ import annotations

from trending_agent.core.models import Lifecycle


def classify(
    z: float,
    rel_velocity: float,
    acceleration: float,
    decline: int,
    categories: int,
    is_new: bool = False,
    z_min: float = 3.0,
    flat: float = 0.05,
    fade_buckets: int = 3,
) -> str:
    if decline >= fade_buckets:
        return Lifecycle.FADING.value
    climbing = rel_velocity > flat
    if climbing and acceleration >= 0 and categories >= 3:
        return Lifecycle.RISING.value
    if climbing:
        return Lifecycle.EMERGING.value if categories < 3 else Lifecycle.PEAKING.value
    if abs(rel_velocity) <= flat:
        return Lifecycle.PEAKING.value if (z >= z_min or is_new) else Lifecycle.FADING.value
    return Lifecycle.PEAKING.value if z >= z_min else Lifecycle.FADING.value   # falling, not yet 3 buckets
