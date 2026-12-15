"""
tests/test_scoring.py

Score formula: ranges, direction of every input, and config loading.
"""
from __future__ import annotations

import pytest

from trending_agent.scoring.score import ScoreInputs, ScoringConfig, load_scoring, score_parts, score_trend


def base(**kw) -> ScoreInputs:
    d = dict(max_z=6, rel_velocity=0.5, categories=3, engagement=0.5, age_days=999, source_quality=0.8,
             spam_penalty=0.0)
    d.update(kw)
    return ScoreInputs(**d)


def s(**kw) -> float:
    return score_trend(base(**kw), ScoringConfig())[0]


def test_score_bounds():
    low, _ = score_trend(ScoreInputs(max_z=0, categories=0, engagement=0, age_days=999, source_quality=0,
                                     spam_penalty=1), ScoringConfig())
    high, _ = score_trend(ScoreInputs(max_z=50, rel_velocity=50, categories=9, engagement=1, age_days=0,
                                      source_quality=1), ScoringConfig())
    assert 0 <= low < 5 and 90 < high <= 100


def test_each_input_moves_the_score_the_right_way():
    ref = s()
    assert s(max_z=10) > ref > s(max_z=3)
    assert s(rel_velocity=3) > ref > s(rel_velocity=-1)
    assert s(categories=5) > ref > s(categories=1)
    assert s(engagement=1) > ref > s(engagement=0)
    assert s(age_days=2) > ref                      # new term bonus
    assert s(source_quality=1) > ref > s(source_quality=0.2)
    assert s(spam_penalty=1) < ref


def test_inputs_are_capped():
    assert s(max_z=12) == s(max_z=500)
    assert s(categories=5) == s(categories=12)
    assert score_parts(base(rel_velocity=-5)).velocity == 0     # falling counts as zero, not negative


def test_novelty_window():
    p = score_parts(base(age_days=6.9))
    q = score_parts(base(age_days=7.1))
    assert p.novelty == 1 and q.novelty == 0
    assert score_parts(ScoreInputs(age_days=None)).novelty == 1


def test_weights_follow_the_spec():
    w = ScoringConfig().weights
    assert (w.z, w.velocity, w.cross_source, w.engagement, w.novelty, w.source_quality, w.spam_penalty) == \
        (0.30, 0.20, 0.25, 0.10, 0.10, 0.05, 0.20)


def test_x_is_the_weighted_sum():
    _, p = score_trend(base(max_z=12, rel_velocity=0, categories=5, engagement=1, age_days=0, source_quality=1),
                       ScoringConfig())
    assert p.x == pytest.approx(0.30 + 0 + 0.25 + 0.10 + 0.10 + 0.05)


def test_source_quality_lookup():
    q = ScoringConfig(source_quality={"default": 0.5, "by_category": {"news": 0.9},
                                      "by_source": {"reddit_news": 0.6}}).source_quality
    assert q.of("reddit_news", "news") == 0.6 and q.of("x", "news") == 0.9 and q.of("x", "social") == 0.5
    assert q.of("x", None) == 0.5


def test_config_file_loads():
    cfg = load_scoring()
    assert cfg.weights.cross_source == 0.25 and cfg.detection.sizes == ["1d"]
    assert cfg.detection.min_history_buckets["1d"] == 7 and cfg.source_quality.of("a", "search") == 1.0
