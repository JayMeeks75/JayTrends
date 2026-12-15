"""
trending_agent/scoring/score.py

Trend score, 0-100, from config/scoring.yaml:

    x = 0.30*z + 0.20*velocity + 0.25*cross_source + 0.10*engagement
      + 0.10*novelty + 0.05*source_quality - 0.20*spam_penalty        (each scaled 0..1)
    score = 100 * sigmoid(k * (x - mid))

    from trending_agent.scoring.score import ScoreInputs, score_trend, load_scoring
    s, parts = score_trend(ScoreInputs(max_z=8, rel_velocity=1.2, categories=3), load_scoring())
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field

from trending_agent.core.config import load_yaml


class Weights(BaseModel):
    z: float = 0.30
    velocity: float = 0.20
    cross_source: float = 0.25
    engagement: float = 0.10
    novelty: float = 0.10
    source_quality: float = 0.05
    spam_penalty: float = 0.20


class Scale(BaseModel):
    z_cap: float = 12.0
    velocity_scale: float = 2.0
    categories_cap: int = 5
    novelty_days: float = 7.0
    sigmoid_k: float = 8.0
    sigmoid_mid: float = 0.45


class SourceQuality(BaseModel):
    default: float = 0.7
    by_category: dict[str, float] = Field(default_factory=dict)
    by_source: dict[str, float] = Field(default_factory=dict)

    def of(self, source: str, category: str | None) -> float:
        if source in self.by_source:
            return self.by_source[source]
        if category and category in self.by_category:
            return self.by_category[category]
        return self.default


class Confirm(BaseModel):
    min_categories: int = 2
    category_z_min: float = 2.0
    category_min_count: float = 2.0


class Emergence(BaseModel):
    warmup_days: float = 3.0
    window_hours: int = 24


class ColdStart(BaseModel):
    """Day-one detection on borrowed baselines (detection/coldstart.py)."""
    enabled: bool = True
    window_hours: int = 24
    history_days: int = 28
    min_sources: int = 3
    min_count: int = 6
    min_categories: int = 2
    z_min: float = 4.0
    lift_min: float = 4.0
    category_z_min: float = 2.5
    category_min_count: int = 2
    overdispersion: float = 1.5
    prior_mass: float = 20000.0        # mentions of own history needed to outweigh the borrowed rate
    min_pool_mass: float = 50000.0     # a category pool smaller than this falls back to all mature sources
    use_wordfreq: bool = True          # pip install wordfreq: general-language prior (recommended)
    wordfreq_mix: str = "geometric"    # geometric | max  (max is stricter)
    score_factor: float = 0.85         # provisional trends are scored a little lower
    max_trends: int = 40


class Breakout(BaseModel):
    """Last-hours acceleration across sources (detection/forecast.py: breakouts)."""
    enabled: bool = True
    recent_hours: int = 6
    prior_hours: int = 42
    min_count: int = 6
    min_sources: int = 3
    ratio_min: float = 3.0             # recent hourly rate vs prior hourly rate
    z_min: float = 3.0
    max_items: int = 15


class Detection(BaseModel):
    sizes: list[str] = Field(default_factory=lambda: ["1d"])
    min_history_buckets: dict[str, int] = Field(default_factory=lambda: {"1d": 7, "1h": 24})
    min_count: dict[str, int] = Field(default_factory=lambda: {"1h": 3})
    projection_min_fraction: float = 0.25
    projection_max_factor: float = 4.0
    velocity_window: int = 6
    ewma_alpha: float = 0.5
    fade_buckets: int = 3
    flat_velocity: float = 0.05
    tracked_days: int = 14
    confirm: Confirm = Field(default_factory=Confirm)
    emergence: Emergence = Field(default_factory=Emergence)
    coldstart: ColdStart = Field(default_factory=ColdStart)
    breakout: Breakout = Field(default_factory=Breakout)


class ScoringConfig(BaseModel):
    weights: Weights = Field(default_factory=Weights)
    scale: Scale = Field(default_factory=Scale)
    source_quality: SourceQuality = Field(default_factory=SourceQuality)
    detection: Detection = Field(default_factory=Detection)


@lru_cache(maxsize=1)
def load_scoring() -> ScoringConfig:
    raw: Any = load_yaml("scoring", default={}) or {}
    return ScoringConfig(**raw)


@dataclass
class ScoreInputs:
    max_z: float = 0.0
    rel_velocity: float = 0.0          # climb per bucket / baseline (can be negative)
    categories: int = 0
    engagement: float = 0.5            # 0..1 percentile within each source
    age_days: float | None = None      # None = brand new
    source_quality: float = 0.7
    spam_penalty: float = 0.0          # 0..1


@dataclass
class ScoreParts:
    z: float
    velocity: float
    cross_source: float
    engagement: float
    novelty: float
    source_quality: float
    spam_penalty: float
    x: float = 0.0
    extra: dict[str, float] = field(default_factory=dict)


def _clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def _sigmoid(v: float) -> float:
    return 1 / (1 + math.exp(-max(min(v, 60), -60)))


def score_parts(i: ScoreInputs, cfg: ScoringConfig | None = None) -> ScoreParts:
    cfg = cfg or load_scoring()
    sc = cfg.scale
    novelty = 1.0 if i.age_days is None or i.age_days < sc.novelty_days else 0.0
    return ScoreParts(
        z=_clamp(i.max_z / sc.z_cap),
        velocity=_clamp(math.tanh(i.rel_velocity / sc.velocity_scale)),
        cross_source=_clamp(min(i.categories, sc.categories_cap) / sc.categories_cap),
        engagement=_clamp(i.engagement),
        novelty=novelty,
        source_quality=_clamp(i.source_quality),
        spam_penalty=_clamp(i.spam_penalty),
    )


def score_trend(i: ScoreInputs, cfg: ScoringConfig | None = None) -> tuple[float, ScoreParts]:
    cfg = cfg or load_scoring()
    p, w = score_parts(i, cfg), cfg.weights
    p.x = (w.z * p.z + w.velocity * p.velocity + w.cross_source * p.cross_source
           + w.engagement * p.engagement + w.novelty * p.novelty
           + w.source_quality * p.source_quality - w.spam_penalty * p.spam_penalty)
    value = 100 * _sigmoid(cfg.scale.sigmoid_k * (p.x - cfg.scale.sigmoid_mid))
    return round(min(max(value, 0.0), 100.0), 1), p
