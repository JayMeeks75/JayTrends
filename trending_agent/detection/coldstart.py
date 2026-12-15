"""
trending_agent/detection/coldstart.py

Day-one detection: judge terms on sources that don't have their own history yet.

The spike test (spike.py) needs `min_history_buckets` days of a source's own counts, so
a source added yesterday can't flag anything for a week. This module fills that gap
with a *share-of-voice* model:

    expected mentions of term t on source s (last 24 h)
        = p(t, s) * (all term mentions on source s in the last 24 h)

    p(t, s) = (own count of t on s + k * p_borrowed) / (own mass of s + k)

`p_borrowed` is the term's share among *mature* sources of the same category
(news borrows from GDELT / Guardian backfills, social from Hacker News ...), else among
all mature sources, optionally mixed with general-language word frequency (`wordfreq`,
if installed) so everyday words ("police", "minister") aren't mistaken for news.
`k` (prior_mass) sets how many mentions of a source's own history it takes to outweigh
the borrowed rate; as a source matures its own rate takes over by itself.

    surprise z = 2 * (sqrt(obs + 3/8) - sqrt(exp + 3/8)) / overdispersion     (Anscombe, Poisson)

A term qualifies when, in the last `window_hours`:
    z >= z_min, observed/expected >= lift_min, observed >= min_count,
    seen on >= min_sources sources, and surprising in >= min_categories categories.

Trends found this way are marked provisional: the report shows them with a "day-one"
badge and their score is scaled by `score_factor` until real baselines exist.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core.logging_setup import get_logger
from trending_agent.detection.timeseries import floor

if TYPE_CHECKING:
    from trending_agent.scoring.score import ColdStart
    from trending_agent.storage.db import Database

log = get_logger(__name__)
CHUNK = 500


@dataclass
class CategorySurprise:
    observed: float
    expected: float
    z: float


@dataclass
class ColdCandidate:
    term_id: str
    observed: float
    expected: float
    z: float
    lift: float
    sources: dict[str, float] = field(default_factory=dict)        # source -> mentions in the window
    by_category: dict[str, CategorySurprise] = field(default_factory=dict)
    categories: list[str] = field(default_factory=list)            # categories where it is surprising
    borrowed_share: float = 0.0                                    # share of exp that came from borrowed rates


def anscombe_z(observed: float, expected: float, overdispersion: float = 1.5) -> float:
    return 2.0 * (math.sqrt(observed + 0.375) - math.sqrt(max(expected, 0.0) + 0.375)) / max(overdispersion, 1e-6)


def _wordfreq():
    try:
        from wordfreq import word_frequency
    except ImportError:
        return None
    return word_frequency


def _chunks(items: list, n: int = CHUNK):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def find_coldstart(db: Database, as_of: datetime, cfg: ColdStart, cat_of: dict[str, str],
                   data_start: dict[str, datetime], min_history_days: int = 7,
                   exclude: set[str] | None = None, labels: dict[str, str] | None = None) -> list[ColdCandidate]:
    """Terms rising faster than their borrowed baseline predicts. Best first."""
    exclude = exclude or set()
    win_start = as_of - timedelta(hours=cfg.window_hours)
    hist_end = floor(win_start, "1d")                       # complete days before the window
    hist_start = hist_end - timedelta(days=cfg.history_days)
    mature_before = hist_end - timedelta(days=min_history_days)
    mature = {s for s, d in data_start.items() if d <= mature_before}

    # ---- source masses (all term mentions) in the window and in the history
    mass_now = {r["source"]: float(r["m"]) for r in db.query(
        "SELECT source, sum(count) AS m FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? "
        "AND bucket_start <= ? GROUP BY source", [floor(win_start, "1h"), as_of])}
    if not mass_now:
        return []
    mass_hist = {r["source"]: float(r["m"]) for r in db.query(
        "SELECT source, sum(count) AS m FROM term_obs WHERE bucket_size = '1d' AND bucket_start >= ? "
        "AND bucket_start < ? GROUP BY source", [hist_start, hist_end])}
    # history days per source inside the history range (own-rate strength)
    days_hist = {r["source"]: int(r["n"]) for r in db.query(
        "SELECT source, count(DISTINCT bucket_start) AS n FROM term_obs WHERE bucket_size = '1d' "
        "AND bucket_start >= ? AND bucket_start < ? GROUP BY source", [hist_start, hist_end])}

    # ---- candidate terms: enough mentions, enough sources in the window
    rows = db.query(
        """
        SELECT term_id, source, sum(count) AS c FROM term_obs
        WHERE bucket_size = '1h' AND bucket_start >= ? AND bucket_start <= ?
          AND term_id IN (
            SELECT term_id FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? AND bucket_start <= ?
            GROUP BY term_id HAVING count(DISTINCT source) >= ? AND sum(count) >= ?)
        GROUP BY term_id, source
        """,
        [floor(win_start, "1h"), as_of, floor(win_start, "1h"), as_of, cfg.min_sources, cfg.min_count])
    recent: dict[str, dict[str, float]] = defaultdict(dict)
    for r in rows:
        if r["term_id"] not in exclude:
            recent[r["term_id"]][r["source"]] = float(r["c"])
    if not recent:
        return []
    # must reach min_categories distinct categories at all
    terms = [t for t, src in recent.items() if len({cat_of.get(s, "other") for s in src}) >= cfg.min_categories]
    if not terms:
        return []

    # ---- each candidate's history per source
    own: dict[str, dict[str, float]] = defaultdict(dict)
    for part in _chunks(terms):
        for r in db.query("SELECT term_id, source, sum(count) AS c FROM term_obs WHERE bucket_size = '1d' "
                          "AND bucket_start >= ? AND bucket_start < ? AND list_contains(?, term_id) "
                          "GROUP BY term_id, source", [hist_start, hist_end, part]):
            own[r["term_id"]][r["source"]] = float(r["c"])

    # ---- borrowed pools: mature sources by category, and all mature sources
    cat_mass: dict[str, float] = defaultdict(float)
    for s in mature:
        cat_mass[cat_of.get(s, "other")] += mass_hist.get(s, 0.0)
    glob_mass = sum(cat_mass.values())

    # wordfreq reference: per-source calibration alpha_s = median(observed share / word frequency)
    wf = _wordfreq() if cfg.use_wordfreq else None
    wf_cache: dict[str, float] = {}

    def freq(term: str) -> float:
        if term not in wf_cache:
            text = (labels or {}).get(term, term)
            try:
                wf_cache[term] = float(wf(text.lower(), "en")) if wf else 0.0
            except Exception:  # noqa: BLE001 - odd scripts / tokens
                wf_cache[term] = 0.0
        return wf_cache[term]

    alpha: dict[str, float] = {}
    if wf is not None:
        ratios: dict[str, list[float]] = defaultdict(list)
        for t in terms:
            f = freq(t)
            if f <= 0:
                continue
            for s, c in recent[t].items():
                if mass_now.get(s):
                    ratios[s].append((c / mass_now[s]) / f)
        for s, vals in ratios.items():
            if len(vals) >= 20:
                vals.sort()
                alpha[s] = vals[len(vals) // 2]
        glob_alpha = sorted(alpha.values())[len(alpha) // 2] if alpha else 0.0
    else:
        glob_alpha = 0.0

    k = cfg.prior_mass
    out: list[ColdCandidate] = []
    for t in terms:
        hist = own.get(t, {})
        pool_c: dict[str, float] = defaultdict(float)
        for s, c in hist.items():
            if s in mature:
                pool_c[cat_of.get(s, "other")] += c
        glob_c = sum(pool_c.values())
        p_glob = (glob_c + 0.5) / (glob_mass + 1.0) if glob_mass else 0.0
        f = freq(t) if wf is not None else 0.0

        obs = exp = exp_borrowed = 0.0
        cats: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for s, o in recent[t].items():
            m = mass_now.get(s, 0.0)
            if m <= 0:
                continue
            cat = cat_of.get(s, "other")
            if cat_mass.get(cat, 0.0) >= cfg.min_pool_mass:
                p_b = (pool_c.get(cat, 0.0) + k * p_glob) / (cat_mass[cat] + k)   # category, shrunk to global
            else:
                p_b = p_glob
            if f > 0:
                p_wf = alpha.get(s, glob_alpha) * f
                if p_wf > 0:                                # geometric mix: both must agree it's rare
                    p_b = math.sqrt(max(p_b, 1e-12) * p_wf) if cfg.wordfreq_mix == "geometric" else max(p_b, p_wf)
            own_m = mass_hist.get(s, 0.0) if days_hist.get(s, 0) > 0 else 0.0
            p = (hist.get(s, 0.0) + k * p_b) / (own_m + k)
            e = p * m
            weight = k / (own_m + k)
            obs += o
            exp += e
            exp_borrowed += e * weight
            cats[cat][0] += o
            cats[cat][1] += e
        if obs < cfg.min_count or exp <= 0:
            continue
        z = anscombe_z(obs, exp, cfg.overdispersion)
        lift = obs / max(exp, 1e-9)
        if z < cfg.z_min or lift < cfg.lift_min:
            continue
        by_cat = {c: CategorySurprise(round(o, 2), round(e, 3), round(anscombe_z(o, e, cfg.overdispersion), 2))
                  for c, (o, e) in cats.items()}
        confirmed = sorted(c for c, v in by_cat.items()
                           if v.z >= cfg.category_z_min and v.observed >= cfg.category_min_count)
        if len(confirmed) < cfg.min_categories:
            continue
        out.append(ColdCandidate(t, obs, round(exp, 3), round(z, 2), round(lift, 2), dict(recent[t]), by_cat,
                                 confirmed, round(exp_borrowed / exp, 3) if exp else 1.0))
    out.sort(key=lambda c: (-c.z, -c.observed))
    log.debug("coldstart: %d candidate terms, %d qualified (mature sources: %d)", len(terms), len(out), len(mature))
    return out[: cfg.max_trends]
