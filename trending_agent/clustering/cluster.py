"""
trending_agent/clustering/cluster.py

Groups trends that are the same story, so the top 25 isn't "Air Force", "Cloud One",
"breach" and "Pentagon" as four entries. The highest-scoring member leads the group;
the others are folded into it (their terms, sources, categories and links are merged).

    from trending_agent.clustering.cluster import group_trends
    merged = group_trends(db, trends)          # list[Trend], fewer, with merged terms

Two trends are related when either:
  1. co-mention: one's label appears in at least `co_mention` (50%) of the other's
     recent items (titles/text), or
  2. similar text: their labels + headlines are close in embedding space
     (threshold depends on the embedder; see embed.py).

Grouping is average-linkage (a trend joins a group only if it is related to the group
as a whole, which stops long chains of loosely related topics), with at most
`max_group` (6) members. With `method: hdbscan` and scikit-learn installed, HDBSCAN on
the same similarities is used instead.

settings.yaml:
    clustering:
      enabled: true
      method: auto            # auto (average linkage) | hdbscan
      embedder: auto          # auto | hashing | sentence-transformers
      co_mention: 0.5
      similarity: null        # override the embedder's threshold
      max_group: 6
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from trending_agent.clustering.embed import cosine_matrix, get_embedder
from trending_agent.core.config import Settings, get_settings
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)
DEFAULTS = {"enabled": True, "method": "auto", "embedder": "auto", "co_mention": 0.5, "similarity": None,
            "max_group": 6}


def cluster_settings(settings: Settings | None = None) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(getattr(settings or get_settings(), "clustering", None) or {})
    return cfg


def _loads(v: Any) -> list:
    if isinstance(v, list):
        return v
    try:
        return json.loads(v) if v else []
    except (TypeError, ValueError):
        return []


def _texts(db: Database, trends: list[Trend], now: datetime, per_trend: int = 30) -> dict[str, list[str]]:
    """Recent item titles (+ start of text) for each trend, lower-cased."""
    since = now - timedelta(hours=48)
    ids_by: dict[str, list[str]] = {}
    all_terms = sorted({term for t in trends for term in (t.terms or [t.trend_id])})
    rows = db.query("SELECT term_id, sample_signal_ids FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? "
                    "AND list_contains(?, term_id) ORDER BY bucket_start DESC", [since, all_terms])
    per_term: dict[str, list[str]] = {}
    for r in rows:
        lst = per_term.setdefault(r["term_id"], [])
        for sid in _loads(r["sample_signal_ids"]):
            if sid not in lst and len(lst) < per_trend:
                lst.append(sid)
    for t in trends:
        ids: list[str] = []
        for term in t.terms or [t.trend_id]:
            ids += [i for i in per_term.get(term, []) if i not in ids]
        ids_by[t.trend_id] = ids[:per_trend]
    wanted = sorted({i for v in ids_by.values() for i in v})
    text_of = {r["id"]: f"{r['title'] or ''} {(r['text'] or '')[:300]}".lower()
               for r in (db.query("SELECT id, title, text FROM signals WHERE list_contains(?, id)", [wanted])
                         if wanted else [])}
    return {tid: [text_of[i] for i in ids if i in text_of] for tid, ids in ids_by.items()}


def similarity(db: Database, trends: list[Trend], cfg: dict, now: datetime) -> np.ndarray:
    n = len(trends)
    texts = _texts(db, trends, now)
    sim = np.zeros((n, n), dtype=np.float32)

    # 1. co-mention
    labels = [t.label.lower() for t in trends]
    for i in range(n):
        ti = texts[trends[i].trend_id]
        for j in range(n):
            if i == j or not ti or len(labels[j]) < 3:
                continue
            share = sum(1 for x in ti if labels[j] in x) / len(ti)
            if len(ti) >= 3 and share >= cfg["co_mention"]:
                sim[i, j] = max(sim[i, j], min(1.0, 0.5 + share / 2))
    sim = np.maximum(sim, sim.T)

    # 2. text similarity of label + headlines
    emb = get_embedder(cfg.get("embedder", "auto"))
    docs = [f"{t.label}. {t.label}. " + " ".join(texts[t.trend_id][:8]) for t in trends]
    cos = cosine_matrix(emb.encode(docs))
    thr = float(cfg["similarity"] or emb.threshold)
    # scale so the embedder threshold maps to 0.5 (same meaning as the co-mention scale)
    scaled = np.where(cos >= thr, 0.5 + (cos - thr) / max(1 - thr, 1e-6) / 2, cos / thr * 0.5)
    sim = np.maximum(sim, scaled.astype(np.float32))
    np.fill_diagonal(sim, 1.0)
    return sim


def _average_linkage(sim: np.ndarray, order: list[int], max_group: int) -> list[list[int]]:
    groups: list[list[int]] = []
    for i in order:                                   # strongest trend first: it leads its group
        best, best_s = None, 0.5
        for g in groups:
            if len(g) >= max_group:
                continue
            s = float(np.mean([sim[i, j] for j in g]))
            if s >= best_s:
                best, best_s = g, s
        if best is None:
            groups.append([i])
        else:
            best.append(i)
    return groups


def _hdbscan(sim: np.ndarray, order: list[int], max_group: int) -> list[list[int]]:
    from sklearn.cluster import HDBSCAN
    dist = np.clip(1 - sim, 0, 1).astype(np.float64)
    labels = HDBSCAN(min_cluster_size=2, metric="precomputed", allow_single_cluster=False).fit_predict(dist)
    groups: dict[int, list[int]] = {}
    singles = []
    rank = {i: k for k, i in enumerate(order)}
    for i in order:
        if labels[i] < 0:
            singles.append([i])
        else:
            groups.setdefault(labels[i], []).append(i)
    out: list[list[int]] = []
    for g in groups.values():
        g.sort(key=lambda i: rank[i])
        out += [g[k:k + max_group] for k in range(0, len(g), max_group)]
    return sorted(out + singles, key=lambda g: rank[g[0]])


def merge_group(members: list[Trend]) -> Trend:
    lead = members[0]
    if len(members) == 1:
        return lead

    def union(attr: str, cap: int = 12) -> list:
        out: list = []
        for m in members:
            for x in getattr(m, attr):
                if x not in out:
                    out.append(x)
        return out[:cap]

    terms = []
    for m in members:
        for x in m.terms or [m.trend_id]:
            if x not in terms:
                terms.append(x)
    regions = [r for r in union("regions") if r != "global"] or ["global"]
    return lead.model_copy(update={
        "terms": terms, "sources": union("sources"), "categories": union("categories"), "regions": regions,
        "evidence_urls": union("evidence_urls", 5), "first_seen": min(m.first_seen for m in members),
        "max_z": max(m.max_z for m in members),
    })


def group_trends(db: Database, trends: list[Trend], settings: Settings | None = None,
                 now: datetime | None = None) -> list[Trend]:
    """Merge related trends; returns the merged list in the same order (by lead score)."""
    cfg = cluster_settings(settings)
    if not cfg.get("enabled", True) or len(trends) < 2:
        return trends
    now = now or datetime.now(UTC)
    trends = sorted(trends, key=lambda t: -t.score)
    try:
        sim = similarity(db, trends, cfg, now)
        order = list(range(len(trends)))
        if cfg.get("method") == "hdbscan":
            try:
                groups = _hdbscan(sim, order, int(cfg["max_group"]))
            except ImportError:
                log.warning("clustering.method is hdbscan but scikit-learn isn't installed; using average linkage")
                groups = _average_linkage(sim, order, int(cfg["max_group"]))
        else:
            groups = _average_linkage(sim, order, int(cfg["max_group"]))
    except Exception:
        log.exception("clustering failed; trends left ungrouped")
        return trends
    merged = [merge_group([trends[i] for i in g]) for g in groups]
    folded = len(trends) - len(merged)
    if folded:
        log.info("clustering: %d trends folded into %d groups", folded, sum(1 for g in groups if len(g) > 1))
    return merged


def related_labels(db: Database, trend: Trend) -> list[str]:
    """Labels of the other terms folded into a trend (for display)."""
    others = [t for t in trend.terms if t != trend.trend_id]
    if not others:
        return []
    rows = {r["term_id"]: r["label"] for r in db.query("SELECT term_id, label FROM terms WHERE list_contains(?, term_id)",
                                                         [others])}
    return [rows.get(t, t) for t in others]
