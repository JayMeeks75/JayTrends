"""
tests/test_detection.py

Baseline, spike, velocity, lifecycle, cross-category confirmation, new-term rule,
and the full detect() run over a seeded database.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from trending_agent.core.models import Signal, TermObservation
from trending_agent.detection import velocity as vel
from trending_agent.detection.baseline import compute_baseline, robust_z
from trending_agent.detection.correlate import confirm
from trending_agent.detection.emergence import find_new_terms, history_span_days
from trending_agent.detection.engine import detect
from trending_agent.detection.lifecycle import classify
from trending_agent.detection.spike import bucket_progress, evaluate_series
from trending_agent.detection.timeseries import floor
from trending_agent.scoring.rank import rank_trends, save_trends
from trending_agent.storage.db import Database

AS_OF = datetime(2026, 6, 15, 18, 0, tzinfo=UTC)     # 75% through the day
DAY = timedelta(days=1)


# ------------------------------------------------------------------ helpers --

@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.duckdb")
    yield d
    d.close()


def register(db, mapping: dict[str, str]) -> None:
    """source -> category, stored as one signal per source (that is where categories come from)."""
    db.insert_signals([Signal.build(s, c, native_id=f"anchor-{s}", fetched_at=AS_OF, title=s)
                       for s, c in mapping.items()])


def seed(db, term: str, per_source: dict[str, list[float]], label: str | None = None, hourly: bool = True) -> None:
    """Daily counts per source, oldest -> newest; the last value is today (partial) at AS_OF."""
    db.upsert_terms([(term, label or term, "keyword")], seen_at=AS_OF)
    today = floor(AS_OF, "1d")
    for source, series in per_source.items():
        n = len(series)
        obs = [TermObservation(term_id=term, source=source, bucket_start=today - DAY * (n - 1 - i), count=int(v),
                               weighted_count=float(v), sample_signal_ids=[f"anchor-{source}"])
               for i, v in enumerate(series) if v]
        db.upsert_term_obs(obs, "1d")
        if hourly:
            db.upsert_term_obs([o.model_copy(update={"bucket_start": o.bucket_start + timedelta(hours=1)})
                                for o in obs], "1h")


def flat(n=30, v=5, tail=()):
    s = [v] * n
    for i, x in enumerate(reversed(tail), start=1):
        s[-i] = x
    return s


@pytest.fixture
def two_cats(db):
    register(db, {"news_a": "news", "news_b": "news", "soc_a": "social", "dev_a": "developer", "srch": "search"})
    return db


# --------------------------------------------------------- baseline / spike --

def test_baseline_median_mad():
    b = compute_baseline([3, 4, 2, 5, 3, 4, 100])        # one outlier doesn't move median/MAD much
    assert b.median == 4 and b.mad == 1
    assert robust_z(4 + 1.4826 * 3, b) == pytest.approx(3.0)


def test_baseline_spread_floor():
    b = compute_baseline([0] * 10)
    assert b.mad == 0 and b.spread == 1 and b.sigma == pytest.approx(1.4826)
    assert compute_baseline([]).n == 0


def test_bucket_progress():
    assert bucket_progress(AS_OF, "1d") == pytest.approx(0.75)
    assert bucket_progress(AS_OF, "1h") == 0.0


def test_evaluate_series_spike_projected():
    values = flat(29, 5) + [15]                           # 15 so far today at 75% -> projected 20
    ev = evaluate_series(values, AS_OF, "1d")
    assert ev and ev.projected and ev.current == pytest.approx(20)
    assert ev.z == pytest.approx((20 - 5) / 1.4826)
    assert ev.series[-1] == pytest.approx(20)


def test_evaluate_series_uses_last_complete_bucket_when_it_is_bigger():
    values = flat(28, 5) + [40, 2]
    ev = evaluate_series(values, AS_OF, "1d")
    assert ev.current == 40 and ev.z > 3


def test_evaluate_series_early_in_bucket_ignores_partial():
    early = datetime(2026, 6, 15, 2, 0, tzinfo=UTC)     # 8% of the day
    ev = evaluate_series(flat(29, 5) + [50], early, "1d")
    assert not ev.projected and ev.current == 5


def test_evaluate_series_needs_history():
    assert evaluate_series(flat(5, 5), AS_OF, "1d", min_history=7) is None
    assert evaluate_series(flat(30, 5), AS_OF, "1d", min_history=7, first_valid=27) is None   # source is new
    assert evaluate_series(flat(30, 5), AS_OF, "1d", min_history=7, first_valid=10) is not None


# ----------------------------------------------------------------- velocity --

def test_velocity_and_decline():
    up = [1, 2, 3, 5, 8, 13, 21, 34]
    down = [34, 21, 13, 8, 5, 3, 2, 1]
    assert vel.velocity(up) > 0 > vel.velocity(down)
    assert vel.acceleration(up) > 0
    assert vel.decline_streak(down) >= 3 and vel.decline_streak(up) == 0
    assert vel.velocity([5, 5, 5, 5, 5, 5]) == pytest.approx(0)
    assert vel.slope([1]) == 0 and vel.ewma([]) == []


# ---------------------------------------------------------------- lifecycle --

@pytest.mark.parametrize("kw, expected", [
    (dict(z=6, rel_velocity=0.4, acceleration=1, decline=0, categories=3), "rising"),
    (dict(z=6, rel_velocity=0.4, acceleration=1, decline=0, categories=2), "emerging"),
    (dict(z=6, rel_velocity=0.4, acceleration=-1, decline=0, categories=4), "peaking"),
    (dict(z=6, rel_velocity=0.01, acceleration=0, decline=0, categories=4), "peaking"),
    (dict(z=1, rel_velocity=0.0, acceleration=0, decline=0, categories=4), "fading"),
    (dict(z=6, rel_velocity=-0.3, acceleration=-1, decline=3, categories=4), "fading"),
    (dict(z=0, rel_velocity=0.0, acceleration=0, decline=0, categories=2, is_new=True), "peaking"),
])
def test_lifecycle(kw, expected):
    assert classify(**kw) == expected


# ---------------------------------------------------------------- correlate --

def test_confirm_counts_categories():
    cats = {"news": flat(30, 5, tail=(30,)), "social": flat(30, 5, tail=(25,)), "search": flat(30, 5)}
    c = confirm(cats, AS_OF, "1d")
    assert c.categories == ["news", "social"] and c.confirmed
    assert "search" in c.z_by_category and "search" not in c.categories
    assert not confirm({"news": cats["news"]}, AS_OF, "1d").confirmed


# ------------------------------------------------------------------- engine --

def test_detect_confirmed_spike(two_cats):
    db = two_cats
    seed(db, "big thing", {"news_a": flat(30, 6, tail=(30, 36)), "soc_a": flat(30, 3, tail=(20, 24))},
         label="Big Thing")
    seed(db, "steady", {"news_a": flat(30, 20, tail=(20, 15)), "soc_a": flat(30, 10, tail=(10, 8))})   # today is 75% done
    r = detect(db, as_of=AS_OF)
    assert [t.trend_id for t in r.trends] == ["big thing"]
    t = r.trends[0]
    assert t.label == "Big Thing" and t.max_z > 3 and 0 < t.score <= 100
    assert sorted(t.categories) == ["news", "social"]
    assert t.lifecycle_stage in ("emerging", "rising", "peaking")
    assert t.sources[0] == "news_a" and r.spikes == 1 and r.scanned == 2
    assert t.evidence_urls == [] or all(isinstance(u, str) for u in t.evidence_urls)


def test_detect_drops_single_category(two_cats):
    db = two_cats
    seed(db, "one feed only", {"news_a": flat(30, 6, tail=(30, 40)), "news_b": flat(30, 4, tail=(25,))})
    r = detect(db, as_of=AS_OF)
    assert r.trends == [] and r.unconfirmed == 1 and r.spikes == 1


def test_detect_single_category_allowed_by_config(two_cats):
    from trending_agent.scoring.score import ScoringConfig
    cfg = ScoringConfig()
    cfg.detection.confirm.min_categories = 1
    seed(two_cats, "one feed only", {"news_a": flat(30, 6, tail=(30, 40))})
    assert [t.trend_id for t in detect(two_cats, cfg=cfg, as_of=AS_OF).trends] == ["one feed only"]


def test_detect_waits_for_history(two_cats):
    db = two_cats
    seed(db, "too soon", {"news_a": [0] * 25 + [6, 6, 6, 6, 30], "soc_a": [0] * 25 + [3, 3, 3, 3, 20]})
    r = detect(db, as_of=AS_OF)
    assert r.trends == [] and r.warming_up == 1 and r.not_enough_history


def test_detect_new_source_does_not_fake_spikes(two_cats):
    """A source that began 3 days ago has no baseline of its own, so terms it carries are not judged yet."""
    db = two_cats
    seed(db, "x", {"news_a": [0] * 27 + [8, 9, 30], "soc_a": [0] * 27 + [4, 5, 20]})
    assert detect(db, as_of=AS_OF).trends == []


def test_sources_with_history_are_judged_even_if_another_source_is_new(two_cats):
    db = two_cats
    seed(db, "mixed", {"news_a": flat(30, 6, tail=(30, 36)), "soc_a": flat(30, 3, tail=(20, 24)),
                       "srch": [0] * 28 + [40, 40]})              # 'srch' began 2 days ago
    r = detect(db, as_of=AS_OF)
    t = {x.trend_id: x for x in r.trends}["mixed"]
    assert "srch" not in t.sources and sorted(t.categories) == ["news", "social"]


def test_new_term_rule(two_cats):
    db = two_cats
    seed(db, "old news", {"news_a": flat(30, 5), "soc_a": flat(30, 2), "dev_a": flat(30, 2)})  # sources with history
    today = floor(AS_OF, "1d")
    db.upsert_terms([("brand new", "Brand New", "entity")], seen_at=AS_OF)
    for source, n in (("news_a", 4), ("soc_a", 3), ("dev_a", 3)):
        for sz, off in (("1h", timedelta(hours=10)), ("1d", timedelta())):
            db.upsert_term_obs([TermObservation(term_id="brand new", source=source, bucket_start=today + off,
                                                count=n, weighted_count=n, sample_signal_ids=[f"anchor-{source}"])], sz)
    found = find_new_terms(db, AS_OF, min_sources=3, min_count=5)
    assert [f.term_id for f in found] == ["brand new"] and found[0].sources == 3
    r = detect(db, as_of=AS_OF)
    assert r.new_terms == 1
    t = {x.trend_id: x for x in r.trends}["brand new"]
    assert t.score > 0 and sorted(t.categories) == ["developer", "news", "social"]


def test_new_term_rule_ignores_sources_that_just_started(two_cats):
    db = two_cats
    seed(db, "old news", {"news_a": flat(30, 5)})                              # only news_a has history
    today = floor(AS_OF, "1d")
    for source, n in (("news_a", 4), ("soc_a", 3), ("dev_a", 3)):               # soc_a, dev_a began today
        db.upsert_term_obs([TermObservation(term_id="brand new", source=source,
                                            bucket_start=today + timedelta(hours=10), count=n,
                                            weighted_count=n)], "1h")
    assert find_new_terms(db, AS_OF, min_sources=3, min_count=5) == []
    assert [f.term_id for f in find_new_terms(db, AS_OF, min_sources=1, min_count=4)] == ["brand new"]


def test_new_term_rule_off_during_warmup(two_cats):
    db = two_cats
    seed(db, "fresh", {"news_a": [0] * 29 + [5], "soc_a": [0] * 29 + [3], "dev_a": [0] * 29 + [3]})
    assert history_span_days(db, AS_OF) < 3
    assert find_new_terms(db, AS_OF) == []


def test_tracked_trend_keeps_updating_and_expires(two_cats):
    db = two_cats
    seed(db, "wave", {"news_a": flat(30, 6, tail=(30, 36)), "soc_a": flat(30, 3, tail=(20, 24))})
    first = detect(db, as_of=AS_OF)
    save_trends(db, first.trends)
    assert db.scalar("SELECT count(*) FROM trends") == 1 and db.scalar("SELECT count(*) FROM trend_history") == 1

    later = AS_OF + 3 * DAY                               # no new data: the wave has passed
    r = detect(db, as_of=later)
    assert r.tracked == 1 and r.spikes == 0
    t = r.trends[0]
    assert t.trend_id == "wave" and t.lifecycle_stage == "fading"
    assert t.last_seen == first.trends[0].last_seen        # not bumped, so it can expire
    assert detect(db, as_of=AS_OF + 30 * DAY).trends == []


def test_rank_and_filter():
    from trending_agent.core.models import Trend
    now = AS_OF
    mk = lambda i, score, z, stage="rising": Trend(trend_id=i, label=i, first_seen=now, score=score, max_z=z,
                                                   lifecycle_stage=stage)
    ts = [mk("b", 50, 5), mk("a", 80, 4), mk("c", 50, 9), mk("d", 10, 1, "fading")]
    assert [t.trend_id for t in rank_trends(ts)] == ["a", "c", "b", "d"]
    assert [t.trend_id for t in rank_trends(ts, n=2, min_score=20)] == ["a", "c"]
    assert [t.trend_id for t in rank_trends(ts, stage="fading")] == ["d"]
