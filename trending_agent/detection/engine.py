"""
trending_agent/detection/engine.py

Runs the detection layer end to end over the stored term counts.

    from trending_agent.detection.engine import detect
    result = detect(db)                     # also: detect(db, as_of=some_datetime)
    for t in result.trends[:10]:
        print(t.label, t.score, t.lifecycle_stage)

Steps:
  1. load each term's counts per source (1d buckets; 1h optional)
  2. spike test: robust z-score vs the term's own history (spike.py)
  3. new-term rule: no history, 3+ sources within 24h (emergence.py)
  4. keep trends already tracked so their stage and score keep updating
  5. cross-category confirmation (correlate.py)
  6. velocity, lifecycle stage, score (velocity.py, lifecycle.py, scoring/score.py)
  7. evidence links, regions, ranking (scoring/rank.py)
  8. day-one detection for terms on sources still warming up (coldstart.py; marked provisional)
  9. forecast + momentum per trend (forecast.py)
"""
from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from trending_agent.core.config import Settings, get_settings
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend
from trending_agent.detection import velocity as vel
from trending_agent.detection.coldstart import ColdCandidate, find_coldstart
from trending_agent.detection.correlate import Confirmation, confirm
from trending_agent.detection.emergence import find_new_terms, history_span_days
from trending_agent.detection.lifecycle import classify
from trending_agent.detection.spike import Evaluation, evaluate_series
from trending_agent.detection.timeseries import (
    floor,
    load_source_matrix,
    source_categories,
    source_data_starts,
)
from trending_agent.scoring.rank import rank_trends
from trending_agent.scoring.score import (
    ScoreInputs,
    ScoringConfig,
    load_scoring,
    score_trend,
)

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

RECENT = 3                       # buckets that count as "right now" for source mix
CHUNK = 500
RUNNER_UP_FACTOR = 0.8           # runner-ups (one category only) rank below confirmed trends
METRIC_KEYS = ("views", "score", "stars", "points", "upvotes", "posts", "likes", "comments")


@dataclass
class DetectionResult:
    trends: list[Trend] = field(default_factory=list)
    as_of: datetime | None = None
    history_days: float = 0.0
    scanned: int = 0             # terms examined
    warming_up: int = 0          # skipped: not enough history yet
    spikes: int = 0              # passed the spike test
    new_terms: int = 0           # passed the new-term rule
    unconfirmed: int = 0         # dropped: fewer than min_categories
    tracked: int = 0             # earlier trends re-scored
    coldstart: int = 0           # found on borrowed baselines (provisional)
    runner_ups: list[Trend] = field(default_factory=list)   # spiked but not confirmed across categories

    @property
    def not_enough_history(self) -> bool:
        return self.scanned > 0 and self.warming_up == self.scanned


@dataclass
class _Cand:
    term_id: str
    ev: Evaluation
    per_source: dict[str, list[float]]
    first_valid: int
    size: str
    kind: str                    # spike | new | tracked | coldstart
    existing: dict[str, Any] | None = None
    cold: ColdCandidate | None = None


# ------------------------------------------------------------------ helpers --

def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _loads(v: Any, default: Any) -> Any:
    if v is None:
        return default
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


def _first_index(starts: list[datetime], when: datetime | None) -> int:
    if when is None:
        return 0
    return bisect_left(starts, when)


def _add(a: list[float], b: list[float]) -> list[float]:
    return [x + y for x, y in zip(a, b, strict=False)]


def _total(per_source: dict[str, list[float]], width: int) -> list[float]:
    total = [0.0] * width
    for series in per_source.values():
        total = _add(total, series)
    return total


def _mature(per_source: dict[str, list[float]], starts: list[datetime], data_start: dict[str, datetime],
            min_hist: int) -> tuple[dict[str, list[float]], int] | None:
    """Only sources watched for at least `min_hist` buckets count toward a term's z-score.

    A source that began recently has no baseline, so it can't be judged yet; it joins automatically once
    it has enough history. Returns (those sources' series, first bucket where all of them have data).
    """
    limit = len(starts) - 2 - min_hist
    keep = {src: v for src, v in per_source.items() if _first_index(starts, data_start.get(src)) <= limit}
    if not keep:
        return None
    return keep, max(_first_index(starts, data_start.get(src)) for src in keep)


def _metric(metrics: dict) -> float | None:
    for k in METRIC_KEYS:
        v = metrics.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
    return None


class _Engagement:
    """Percentile of a signal's engagement among the same source's signals over the last 7 days."""

    def __init__(self, db: Database, as_of: datetime) -> None:
        self.db, self.since = db, as_of - timedelta(days=7)
        self._dist: dict[str, list[float]] = {}

    def _distribution(self, source: str) -> list[float]:
        if source not in self._dist:
            rows = self.db.query(
                "SELECT metrics FROM signals WHERE source = ? AND fetched_at >= ? AND metrics IS NOT NULL LIMIT 5000",
                [source, self.since])
            vals = [m for m in (_metric(_loads(r["metrics"], {})) for r in rows) if m is not None]
            self._dist[source] = sorted(vals)
        return self._dist[source]

    def percentile(self, source: str, metrics: dict) -> float | None:
        v = _metric(metrics)
        dist = self._distribution(source) if v is not None else []
        if v is None or not dist:
            return None
        return (bisect_left(dist, v) + bisect_right(dist, v)) / 2 / len(dist)


def _spam_penalty(source_counts: dict[str, float]) -> float:
    """Concentration proxy: nearly all mentions from one source, in few sources, looks like noise."""
    total = sum(source_counts.values())
    if total <= 0:
        return 0.0
    share = max(source_counts.values()) / total
    base = min(max((share - 0.6) / 0.4, 0.0), 1.0)
    return base * (1.0 if len(source_counts) <= 2 else 0.5)


def evaluate_term(db: Database, term_id: str, as_of: datetime, size: str = "1d", history_buckets: int = 28,
                  min_history: int = 7) -> tuple[Evaluation | None, list[float]]:
    """One term's z-score using only sources with enough history (as detect() does).

    Returns (evaluation or None while warming up, total series over every source incl. the partial bucket).
    """
    from trending_agent.detection.timeseries import bucket_starts
    starts = bucket_starts(size, history_buckets + 2, as_of)
    rows = db.query("SELECT source, bucket_start, sum(count) AS c FROM term_obs WHERE term_id = ? AND bucket_size = ? "
                    "AND bucket_start >= ? AND bucket_start <= ? GROUP BY source, bucket_start",
                    [term_id, size, starts[0], starts[-1]])
    index = {b: i for i, b in enumerate(starts)}
    per_source: dict[str, list[float]] = {}
    for r in rows:
        i = index.get(floor(r["bucket_start"], size))
        if i is not None:
            per_source.setdefault(r["source"], [0.0] * len(starts))[i] = float(r["c"])
    everything = _total(per_source, len(starts))
    mature = _mature(per_source, starts, source_data_starts(db, size), min_history)
    if mature is None:
        return None, everything
    keep, first_valid = mature
    return evaluate_series(_total(keep, len(starts)), as_of, size, history_buckets, min_history, first_valid), everything


def _ignored_terms() -> set[str]:
    """term_ids from config/blocklist.yaml ignore_terms (same normalisation as extraction)."""
    try:
        from trending_agent.core.config import load_yaml
        from trending_agent.extraction.canonicalize import term_key
        terms = (load_yaml("blocklist", default={}) or {}).get("ignore_terms", []) or []
        return {term_key(str(t)) for t in terms if t}
    except Exception:
        log.warning("blocklist unreadable; ignore_terms not applied", exc_info=True)
        return set()


# ------------------------------------------------------------------- detect --

def detect(db: Database, settings: Settings | None = None, cfg: ScoringConfig | None = None,
           as_of: datetime | None = None) -> DetectionResult:
    settings = settings or get_settings()
    cfg = cfg or load_scoring()
    th, det = settings.thresholds, cfg.detection
    as_of = (as_of or datetime.now(UTC)).astimezone(UTC)
    result = DetectionResult(as_of=as_of, history_days=history_span_days(db, as_of))
    buckets = th.baseline_buckets + 2
    cat_of = source_categories(db)

    cands: dict[str, _Cand] = {}
    matrices: dict[str, tuple[list[datetime], dict[str, dict[str, list[float]]], dict[str, datetime]]] = {}
    scanned: set[str] = set()
    judged: set[str] = set()

    # ---- spike test
    for size in det.sizes:
        min_count = det.min_count.get(size, th.min_count)
        min_hist = det.min_history_buckets.get(size, 7)
        starts, matrix = load_source_matrix(db, size, buckets, min_total=min_count, end=as_of)
        data_start = source_data_starts(db, size)
        matrices[size] = (starts, matrix, data_start)
        for term, per_source in matrix.items():
            everything = _total(per_source, len(starts))
            if max(everything[-2], everything[-1] * det.projection_max_factor) < min_count:
                continue                                      # can't reach min_count even when projected
            scanned.add(term)
            mature = _mature(per_source, starts, data_start, min_hist)
            if mature is None:
                continue
            keep, first_valid = mature
            total = _total(keep, len(starts))
            ev = evaluate_series(total, as_of, size, th.baseline_buckets, min_hist, first_valid,
                                 det.projection_min_fraction, det.projection_max_factor)
            if ev is None:
                continue
            judged.add(term)
            if ev.z >= th.z_min and ev.current >= min_count:
                old = cands.get(term)
                if old is None or ev.z > old.ev.z:
                    cands[term] = _Cand(term, ev, keep, first_valid, size, "spike")
    result.scanned = len(scanned)
    result.warming_up = len(scanned - judged)
    result.spikes = len(cands)

    # ---- new-term rule (needs history in the database; see emergence.py)
    new_ids: set[str] = set()
    base_size = det.sizes[0]
    starts0, matrix0, _ = matrices[base_size]
    for nt in find_new_terms(db, as_of, th.new_term_min_sources, th.min_count,
                             det.emergence.window_hours, det.emergence.warmup_days):
        per_source = matrix0.get(nt.term_id)
        if per_source is None:
            continue
        new_ids.add(nt.term_id)             # a brand-new term has no baseline: judge it on every source
        total = _total(per_source, len(starts0))
        ev = evaluate_series(total, as_of, base_size, th.baseline_buckets, 0, 0,
                             det.projection_min_fraction, det.projection_max_factor)
        if ev is not None:
            cands[nt.term_id] = _Cand(nt.term_id, ev, per_source, 0, base_size, "new")
    result.new_terms = len(new_ids)

    # ---- trends we already track keep getting re-scored
    cutoff = as_of - timedelta(days=det.tracked_days)
    existing = {r["trend_id"]: r for r in db.query(
        "SELECT trend_id, first_seen, last_seen FROM trends WHERE last_seen >= ?", [cutoff])}
    min_hist0 = det.min_history_buckets.get(base_size, 7)
    for tid, row in existing.items():
        if tid in cands:
            cands[tid].existing = row
            continue
        per_source = matrix0.get(tid)
        if per_source is None:
            continue
        mature = _mature(per_source, starts0, matrices[base_size][2], min_hist0)
        if mature is None:
            continue
        per_source, fv = mature
        total = _total(per_source, len(starts0))
        ev = evaluate_series(total, as_of, base_size, th.baseline_buckets, min_hist0, fv,
                             det.projection_min_fraction, det.projection_max_factor)
        if ev is not None:
            cands[tid] = _Cand(tid, ev, per_source, fv, base_size, "tracked", row)
            result.tracked += 1

    # ---- day-one rule: terms on sources without their own history yet (borrowed baselines)
    cs = det.coldstart
    if cs.enabled:
        lbl = {r["term_id"]: r["label"] for r in db.query(
            "SELECT term_id, label FROM terms WHERE last_seen >= ?", [as_of - timedelta(hours=cs.window_hours + 2)])}
        settled = {k for k, v in cands.items() if v.kind != "tracked"}   # a day-one read beats a stale re-score
        for cc in find_coldstart(db, as_of, cs, cat_of, matrices[base_size][2], min_hist0,
                                 exclude=settled, labels=lbl):
            per_source = matrix0.get(cc.term_id) or _term_matrix(db, cc.term_id, starts0)
            if not per_source:
                continue
            ev = evaluate_series(_total(per_source, len(starts0)), as_of, base_size, th.baseline_buckets, 0, 0,
                                 det.projection_min_fraction, det.projection_max_factor)
            if ev is None:
                continue
            ev = replace(ev, z=cc.z, current=max(ev.current, cc.observed))
            prev = cands.get(cc.term_id)
            if prev is not None and prev.kind == "tracked":
                result.tracked -= 1
            cands[cc.term_id] = _Cand(cc.term_id, ev, per_source, 0, base_size, "coldstart",
                                      existing=prev.existing if prev else existing.get(cc.term_id), cold=cc)
            result.coldstart += 1

    # ---- blocklist: terms added to ignore_terms after they were counted stop showing up at once
    ignored = _ignored_terms()
    if ignored:
        for term in [t for t in cands if t in ignored]:
            del cands[term]

    if not cands:
        return result

    # ---- context from the database for every candidate
    ids = list(cands)
    labels: dict[str, str] = {}
    for part in _chunks(ids):
        for r in db.query("SELECT term_id, label FROM terms WHERE list_contains(?, term_id)", [part]):
            labels[r["term_id"]] = r["label"]
    first_obs: dict[str, datetime] = {}
    for part in _chunks(ids):
        for r in db.query("SELECT term_id, min(bucket_start) AS f FROM term_obs "
                          "WHERE bucket_size = '1h' AND list_contains(?, term_id) GROUP BY term_id", [part]):
            first_obs[r["term_id"]] = r["f"]
    samples = _sample_ids(db, ids, as_of)
    sig_rows = _signals(db, {i for v in samples.values() for i in v})
    engagement = _Engagement(db, as_of)

    trends: list[Trend] = []
    runner_ups: list[Trend] = []
    for term, c in cands.items():
        starts, _, data_start = matrices[c.size]
        size_cfg_hist = det.min_history_buckets.get(c.size, 7)

        by_cat: dict[str, list[float]] = {}
        for src, series in c.per_source.items():
            cat = cat_of.get(src, "other")
            by_cat[cat] = _add(by_cat[cat], series) if cat in by_cat else list(series)
        if c.cold is not None:
            conf = Confirmation(categories=list(c.cold.categories),
                                z_by_category={k: v.z for k, v in c.cold.by_category.items()},
                                min_categories=cs.min_categories)
        else:
            conf = confirm(
                by_cat, as_of, c.size, th.baseline_buckets, c.first_valid,
                det.confirm.min_categories, det.confirm.category_z_min, det.confirm.category_min_count,
                det.projection_min_fraction, det.projection_max_factor)
        runner_up = not conf.confirmed and c.kind != "tracked"
        if runner_up:
            result.unconfirmed += 1      # kept aside: fills the report on quiet days (settings.min_trends)

        ev = c.ev
        v = vel.velocity(ev.series, det.velocity_window, det.ewma_alpha)
        acc = vel.acceleration(ev.series, det.velocity_window, det.ewma_alpha)
        lvl = max(vel.level(ev.series, det.ewma_alpha), 1.0)
        rel_baseline = v / max(ev.baseline.median, 1.0)
        rel_level = v / lvl
        stage = classify(ev.z, rel_level, acc, vel.decline_streak(ev.series, det.ewma_alpha), conf.count,
                         is_new=term in new_ids, z_min=th.z_min, flat=det.flat_velocity,
                         fade_buckets=det.fade_buckets)

        recent = {s: sum(v_[-RECENT:]) for s, v_ in c.per_source.items() if sum(v_[-RECENT:]) > 0}
        if c.cold is not None:
            recent = {s: n for s, n in c.cold.sources.items() if n > 0} or recent
        q_total = sum(recent.values()) or 1.0
        quality = sum(cfg.source_quality.of(s, cat_of.get(s)) * n for s, n in recent.items()) / q_total

        percentiles = []
        sigs = [sig_rows[i] for i in samples.get(term, []) if i in sig_rows]
        for s in sigs:
            p = engagement.percentile(s["source"], _loads(s["metrics"], {}))
            if p is not None:
                percentiles.append(p)
        eng = sum(percentiles) / len(percentiles) if percentiles else 0.5

        f_obs = first_obs.get(term)
        watched = ((f_obs - min((data_start[s] for s in recent if s in data_start), default=f_obs)).days
                   if f_obs else 0)
        age_days = (as_of - f_obs).total_seconds() / 86400 if f_obs and watched >= size_cfg_hist else 999.0

        score, _ = score_trend(ScoreInputs(
            max_z=max(ev.z, 0.0), rel_velocity=rel_baseline, categories=conf.count, engagement=eng,
            age_days=age_days, source_quality=quality, spam_penalty=_spam_penalty(recent)), cfg)
        if c.cold is not None:
            score = round(score * cs.score_factor, 1)
        if runner_up:
            score = round(score * RUNNER_UP_FACTOR, 1)
        extra: dict[str, Any] = {"z_by_category": conf.z_by_category, "acceleration": round(acc, 3),
                                 "baseline_median": ev.baseline.median}
        if c.cold is not None:
            extra.update({"lift": c.cold.lift, "observed_24h": c.cold.observed, "expected_24h": c.cold.expected,
                          "borrowed_share": c.cold.borrowed_share})

        old = c.existing or {}
        urls: list[str] = []
        seen_src: set[str] = set()
        for s in sorted(sigs, key=lambda x: x.get("published_at") or as_of, reverse=True):
            if s["url"] and s["url"] not in urls and s["source"] not in seen_src:
                urls.append(s["url"])
                seen_src.add(s["source"])
        for s in sigs:                                        # fill up with more links from the same sources
            if len(urls) >= 5:
                break
            if s["url"] and s["url"] not in urls:
                urls.append(s["url"])
        regions = sorted({s["region"] for s in sigs if s["region"] and s["region"] != "global"}) or ["global"]
        last_seen = old["last_seen"] if c.kind == "tracked" else as_of
        if runner_up:
            extra["runner_up"] = True
        (runner_ups if runner_up else trends).append(Trend(
            trend_id=term, label=labels.get(term, term), terms=[term],
            first_seen=old.get("first_seen") or f_obs or as_of, last_seen=last_seen,
            lifecycle_stage=stage, score=score, max_z=round(max(ev.z, 0.0), 2), velocity=round(v, 3),
            sources=[s for s, _ in sorted(recent.items(), key=lambda kv: -kv[1])[:10]],
            categories=conf.categories or sorted(by_cat)[:3], regions=regions, evidence_urls=urls[:5],
            detector=c.kind, provisional=c.cold is not None, signals=extra))

    if trends:
        from trending_agent.clustering.cluster import group_trends
        trends = group_trends(db, trends, settings, now=as_of)
        from trending_agent.detection.forecast import annotate
        annotate(db, trends, as_of, cfg)
    result.trends = rank_trends(trends)
    if runner_ups:
        taken = {x for t in result.trends for x in (t.terms or [t.trend_id])}
        runner_ups = rank_trends([t for t in runner_ups if t.trend_id not in taken], n=50)
        from trending_agent.detection.forecast import annotate
        annotate(db, runner_ups, as_of, cfg)
        result.runner_ups = rank_trends(runner_ups)
    log.info("detect: scanned %d terms, %d spikes, %d new, %d tracked, %d day-one, %d unconfirmed, %d trends",
             result.scanned, result.spikes, result.new_terms, result.tracked, result.coldstart, result.unconfirmed,
             len(result.trends))
    return result


def _term_matrix(db: Database, term_id: str, starts: list[datetime]) -> dict[str, list[float]]:
    """One term's daily counts per source over `starts` (for terms below the matrix's min_total)."""
    rows = db.query("SELECT source, bucket_start, sum(count) AS c FROM term_obs WHERE term_id = ? AND bucket_size = '1d' "
                    "AND bucket_start >= ? AND bucket_start <= ? GROUP BY source, bucket_start",
                    [term_id, starts[0], starts[-1]])
    index = {b: i for i, b in enumerate(starts)}
    out: dict[str, list[float]] = {}
    for r in rows:
        i = index.get(floor(r["bucket_start"], "1d"))
        if i is not None:
            out.setdefault(r["source"], [0.0] * len(starts))[i] = float(r["c"])
    return out


def _sample_ids(db: Database, ids: list[str], as_of: datetime, per_term: int = 12) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    since = as_of - timedelta(hours=48)
    for part in _chunks(ids):
        rows = db.query(
            "SELECT term_id, sample_signal_ids FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? "
            "AND list_contains(?, term_id) ORDER BY bucket_start DESC", [since, part])
        for r in rows:
            lst = out.setdefault(r["term_id"], [])
            for sid in _loads(r["sample_signal_ids"], []):
                if sid not in lst and len(lst) < per_term:
                    lst.append(sid)
    return out


def _signals(db: Database, ids: set[str]) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for part in _chunks(sorted(ids)):
        for r in db.query("SELECT id, source, url, region, published_at, metrics FROM signals "
                          "WHERE list_contains(?, id)", [part]):
            rows[r["id"]] = r
    return rows
