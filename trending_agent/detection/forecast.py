"""
trending_agent/detection/forecast.py

Where each trend is heading, and what is breaking out in the last few hours.

    annotate(db, trends, as_of)       # fills trend.forecast and adds momentum / spread to trend.signals
    find_breakouts(db, as_of)          # terms accelerating right now (hourly, share-of-voice)

Forecast (per trend, from its daily mentions; hourly momentum when history is short):

    damped Holt trend on log(1 + mentions/day)  ->  next 3 days
    growth_7d   expected mentions in the next 7 days vs the last 7 days (fraction, e.g. 0.8 = +80%)
    momentum    share of each source's mentions, last 6 h vs the 42 h before (1.0 = steady)
    outlook     accelerating | growing | plateau | cooling
    confidence  0..1: how much history it rests on, how many categories, how well the curve fits

Spread path: the order in which source categories first carried the trend in the last
14 days ("developer → news → search"). Trends that start in developer, academic or
finance sources and then reach news are the classic early leads.

Breakouts compare each term's share of every source's mentions in the last `recent_hours`
with its share in the `prior_hours` before, so a source that just started (or a busy hour)
can't make everything look like it is breaking out.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core.logging_setup import get_logger
from trending_agent.detection.coldstart import anscombe_z
from trending_agent.detection.spike import bucket_progress
from trending_agent.detection.timeseries import bucket_starts, floor

log = get_logger(__name__)

if TYPE_CHECKING:
    from trending_agent.core.models import Trend
    from trending_agent.scoring.score import Breakout, ScoringConfig
    from trending_agent.storage.db import Database

LEAD_CATEGORIES = ("developer", "academic", "finance", "government", "commerce", "jobs_economy")


# --------------------------------------------------------------- math ---

def holt_damped(values: list[float], alpha: float = 0.5, beta: float = 0.3, phi: float = 0.85,
                horizon: int = 3) -> tuple[list[float], float]:
    """Damped-trend exponential smoothing on log1p(values). Returns (forecast, mean abs error in log space)."""
    if not values:
        return [0.0] * horizon, 1.0
    y = [math.log1p(max(v, 0.0)) for v in values]
    level, trend = y[0], (y[1] - y[0]) if len(y) > 1 else 0.0
    errs = []
    for v in y[1:]:
        pred = level + phi * trend
        errs.append(abs(v - pred))
        new_level = alpha * v + (1 - alpha) * pred
        trend = beta * (new_level - level) + (1 - beta) * phi * trend
        level = new_level
    out, damp = [], 0.0
    for h in range(1, horizon + 1):
        damp += phi ** h
        out.append(max(math.expm1(level + damp * trend), 0.0))
    return out, (sum(errs) / len(errs)) if errs else 1.0


def outlook(slope: float, mom: float, growth: float) -> str:
    if mom >= 1.6 and (slope > 0 or growth > 0.2):
        return "accelerating"
    if growth > 0.15 or slope > 0.1:
        return "growing"
    if growth < -0.25 or (slope < -0.1 and mom < 0.8):
        return "cooling"
    return "plateau"


# ------------------------------------------------------------ helpers ---

def _series(db: Database, terms: list[str], size: str, buckets: int, end: datetime,
            sources: set[str] | None = None) -> list[float]:
    starts = bucket_starts(size, buckets, end)
    rows = db.query("SELECT source, bucket_start, sum(count) AS c FROM term_obs WHERE bucket_size = ? "
                    "AND bucket_start >= ? AND bucket_start <= ? AND list_contains(?, term_id) GROUP BY ALL",
                    [size, starts[0], starts[-1], terms])
    idx = {b: i for i, b in enumerate(starts)}
    out = [0.0] * len(starts)
    for r in rows:
        if sources is not None and r["source"] not in sources:
            continue
        i = idx.get(floor(r["bucket_start"], size))
        if i is not None:
            out[i] += float(r["c"])
    return out


def share_momentum(db: Database, terms: list[str], as_of: datetime, recent_hours: int = 6,
                   prior_hours: int = 42) -> float | None:
    """Term's share of each source's mentions, last `recent_hours` vs the `prior_hours` before.

    Only sources that were already collecting for most of the prior window count, so a source that
    started an hour ago (or a busy hour on one feed) doesn't fake acceleration. None = no such source.
    """
    r_start = floor(as_of - timedelta(hours=recent_hours - 1), "1h")
    p_start = r_start - timedelta(hours=prior_hours)
    rows = db.query(
        "SELECT source, sum(CASE WHEN bucket_start >= ? THEN count ELSE 0 END) AS r, "
        "sum(CASE WHEN bucket_start < ? THEN count ELSE 0 END) AS p, min(bucket_start) AS first "
        "FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? AND bucket_start <= ? GROUP BY source",
        [r_start, r_start, p_start, as_of])
    mass = {r["source"]: (float(r["r"]), float(r["p"])) for r in rows
            if r["first"] <= p_start + timedelta(hours=prior_hours // 2) and r["p"] and r["r"]}
    if not mass:
        return None
    t_rows = db.query(
        "SELECT source, sum(CASE WHEN bucket_start >= ? THEN count ELSE 0 END) AS r, "
        "sum(CASE WHEN bucket_start < ? THEN count ELSE 0 END) AS p FROM term_obs WHERE bucket_size = '1h' "
        "AND bucket_start >= ? AND bucket_start <= ? AND list_contains(?, term_id) GROUP BY source",
        [r_start, r_start, p_start, as_of, terms])
    obs = exp = 0.0
    for r in t_rows:
        if r["source"] not in mass:
            continue
        mr, mp = mass[r["source"]]
        obs += float(r["r"])
        exp += float(r["p"]) / mp * mr
    if obs + exp < 2:
        return None
    return round((obs + 0.5) / (exp + 0.5), 2)


def spread_path(db: Database, terms: list[str], as_of: datetime, days: int = 14) -> list[dict]:
    rows = db.query(
        "SELECT s.category, min(o.bucket_start) AS first FROM term_obs o "
        "JOIN (SELECT source, any_value(category) AS category FROM signals GROUP BY source) s USING (source) "
        "WHERE o.bucket_size = '1h' AND o.bucket_start >= ? AND o.bucket_start <= ? AND list_contains(?, o.term_id) "
        "GROUP BY s.category ORDER BY first", [as_of - timedelta(days=days), as_of, terms])
    return [{"category": r["category"], "first": r["first"].isoformat()} for r in rows]


def forecast_series(daily: list[float], mom: float | None, as_of: datetime, categories: int,
                    today_all: float | None = None, scale: float | None = None) -> dict:
    """daily: complete days + the current partial day (last item), from steadily collected sources only.
    mom: share-of-voice momentum (None = unknown). today_all: mentions over every source in the last 24 h.
    scale: every source / steady sources over the last 24 h (lifts the fitted curve to full volume)."""
    frac = bucket_progress(as_of, "1d")
    complete, partial = daily[:-1], daily[-1]
    today = partial / max(frac, 0.25)
    first = next((i for i, v in enumerate(complete) if v > 0), len(complete))
    hist = complete[first:] + [today]
    m = 1.0 if mom is None else mom
    if len(hist) >= 3 and sum(hist[-3:]) >= 3:
        fc, err = holt_damped(hist)
        y = [math.log1p(v) for v in hist[-4:]]
        slope = (y[-1] - y[0]) / max(len(y) - 1, 1)
        last7 = sum(hist[-7:]) or 1.0
        nxt = list(fc) + [fc[-1] * (0.9 ** k) for k in range(1, 5)]
        growth = sum(nxt[:7]) / last7 * (min(len(hist), 7) / 7) - 1.0
        conf = (min(len(hist), 14) / 14) * 0.5 + min(categories, 4) / 4 * 0.3 + max(0.0, 1 - err) * 0.2
        basis = "curve"
        if scale and scale > 1:                             # fitted on steady sources: show at full volume
            fc = [v * scale for v in fc]
    else:                                     # day one: today's level, bent by share-of-voice momentum
        level = today_all if today_all else today          # last 24 h over every source
        g = max(min(m, 2.5), 0.4) ** 0.35     # per-day factor, damped below
        fc, f = [], level
        for h in range(1, 4):
            f *= g ** (0.8 ** (h - 1))
            fc.append(f)
        nxt = fc + [fc[-1] * (0.9 ** k) for k in range(1, 5)]
        growth = (sum(nxt) / 7) / max(level, 1e-9) - 1.0 if level else 0.0
        slope = math.log(g)
        conf = 0.1 + min(categories, 4) / 4 * 0.15 + (0.1 if mom is not None else 0.0)
        basis = "momentum" if mom is not None else "too early"
    return {
        "outlook": outlook(slope, m, growth),
        "growth_7d": round(max(min(growth, 10.0), -1.0), 2),
        "next_days": [round(v, 1) for v in fc],
        "momentum": mom,
        "confidence": round(min(max(conf, 0.05), 0.95), 2),
        "basis": basis,
    }


# ----------------------------------------------------------- annotate ---

def annotate(db: Database, trends: list[Trend], as_of: datetime, cfg: ScoringConfig | None = None) -> None:
    from trending_agent.detection.timeseries import source_data_starts
    starts = source_data_starts(db, "1d")
    steady = {s for s, d in starts.items() if d <= floor(as_of, "1d") - timedelta(days=7)}
    bo = cfg.detection.breakout if cfg is not None else None
    rh, ph = (bo.recent_hours, bo.prior_hours) if bo else (6, 42)
    for t in trends:
        terms = t.terms or [t.trend_id]
        try:
            daily = _series(db, terms, "1d", 22, as_of, steady)
            last24 = _series(db, terms, "1h", 24, as_of)
            last24_steady = _series(db, terms, "1h", 24, as_of, steady)
            mom = share_momentum(db, terms, as_of, rh, ph)
            all24, st24 = sum(last24), sum(last24_steady)
            fc = forecast_series(daily, mom, as_of, len(t.categories), all24, (all24 / st24) if st24 else None)
            path = spread_path(db, terms, as_of)
        except Exception:
            log.debug("forecast failed for %s", t.trend_id, exc_info=True)
            continue
        t.forecast = fc
        cats = [p["category"] for p in path]
        t.signals = {**(t.signals or {}), "momentum": mom, "spread": cats,
                     "lead_signal": bool(cats and cats[0] in LEAD_CATEGORIES and "news" in cats[1:])}


# ---------------------------------------------------------- breakouts ---

@dataclass
class BreakoutTerm:
    term_id: str
    label: str
    recent: float                    # mentions in the recent window
    expected: float                  # expected from its prior share of each source
    ratio: float
    z: float
    sources: dict[str, float] = field(default_factory=dict)
    categories: list[str] = field(default_factory=list)


def find_breakouts(db: Database, as_of: datetime, cfg: Breakout | None = None,
                   exclude: set[str] | None = None) -> list[BreakoutTerm]:
    from trending_agent.detection.timeseries import source_categories
    from trending_agent.scoring.score import Breakout
    cfg = cfg or Breakout()
    exclude = exclude or set()
    r_start = floor(as_of - timedelta(hours=cfg.recent_hours - 1), "1h")
    p_start = r_start - timedelta(hours=cfg.prior_hours)
    # sources that were already running for most of the prior window
    ok = {r["source"] for r in db.query(
        "SELECT source FROM term_obs WHERE bucket_size = '1h' AND bucket_start <= ? GROUP BY source "
        "HAVING min(bucket_start) <= ?", [as_of, p_start + timedelta(hours=cfg.prior_hours // 2)])}
    if not ok:
        return []
    mass = defaultdict(lambda: [0.0, 0.0])
    for r in db.query("SELECT source, sum(CASE WHEN bucket_start >= ? THEN count ELSE 0 END) AS r, "
                      "sum(CASE WHEN bucket_start < ? THEN count ELSE 0 END) AS p FROM term_obs "
                      "WHERE bucket_size = '1h' AND bucket_start >= ? AND bucket_start <= ? GROUP BY source",
                      [r_start, r_start, p_start, as_of]):
        if r["source"] in ok:
            mass[r["source"]] = [float(r["r"]), float(r["p"])]
    rows = db.query(
        """
        WITH w AS (
          SELECT term_id, source, sum(CASE WHEN bucket_start >= ? THEN count ELSE 0 END) AS r,
                 sum(CASE WHEN bucket_start < ? THEN count ELSE 0 END) AS p
          FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? AND bucket_start <= ?
          GROUP BY term_id, source)
        SELECT * FROM w WHERE term_id IN (
          SELECT term_id FROM w WHERE r > 0 GROUP BY term_id HAVING sum(r) >= ? AND count(DISTINCT source) >= ?)
        """, [r_start, r_start, p_start, as_of, cfg.min_count, cfg.min_sources])
    per: dict[str, dict[str, tuple[float, float]]] = defaultdict(dict)
    for r in rows:
        if r["source"] in ok and r["term_id"] not in exclude:
            per[r["term_id"]][r["source"]] = (float(r["r"]), float(r["p"]))
    cat_of = source_categories(db)
    out: list[BreakoutTerm] = []
    for term, src in per.items():
        obs = exp = 0.0
        recent: dict[str, float] = {}
        for s, (rc, pc) in src.items():
            mr, mp = mass[s]
            if mp <= 0 or mr <= 0:
                continue
            obs += rc
            exp += (pc + 0.5) / (mp + 1.0) * mr
            if rc:
                recent[s] = rc
        if obs < cfg.min_count or len(recent) < cfg.min_sources or exp <= 0:
            continue
        ratio, z = obs / exp, anscombe_z(obs, exp, 1.3)
        if ratio >= cfg.ratio_min and z >= cfg.z_min:
            out.append(BreakoutTerm(term, term, obs, round(exp, 2), round(ratio, 1), round(z, 1), recent,
                                    sorted({cat_of.get(s, "other") for s in recent})))
    out.sort(key=lambda b: (-b.z, -b.ratio))
    out = out[: cfg.max_items]
    if out:
        labels = {r["term_id"]: r["label"] for r in db.query(
            "SELECT term_id, label FROM terms WHERE list_contains(?, term_id)", [[b.term_id for b in out]])}
        for b in out:
            b.label = labels.get(b.term_id, b.term_id)
    return out
