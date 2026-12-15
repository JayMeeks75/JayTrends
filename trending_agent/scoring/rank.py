"""
trending_agent/scoring/rank.py

Order trends for the report and store them.

    ranked = rank_trends(trends, n=25, min_score=40)
    save_trends(db, ranked)
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

STAGE_ORDER = {"rising": 0, "emerging": 1, "peaking": 2, "fading": 3}


def rank_trends(trends: Iterable[Trend], n: int | None = None, min_score: float = 0.0,
                stage: str | None = None) -> list[Trend]:
    """Highest score first; ties go to the stronger spike, then the earlier life stage."""
    items = [t for t in trends if t.score >= min_score and (stage is None or t.lifecycle_stage == stage)]
    items.sort(key=lambda t: (-t.score, -t.max_z, STAGE_ORDER.get(t.lifecycle_stage, 9), t.label.lower()))
    return items[:n] if n else items


def save_trends(db: Database, trends: Iterable[Trend]) -> int:
    """Insert or update trends and add a score snapshot to trend_history."""
    return db.upsert_trends(list(trends), snapshot=True)


_WORD = re.compile(r"[\w']+", re.UNICODE)


def _tokens(label: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(label or "")}


def _generic(label: str) -> bool:
    """Too vague to stand alone as a trend: 'CA', or a common lowercase word like 'theory'."""
    words = _WORD.findall(label or "")
    if not words or len(label.strip()) <= 2:
        return True
    if len(words) == 1 and label.islower():
        try:
            from wordfreq import zipf_frequency
            return zipf_frequency(label, "en") >= 4.0
        except ImportError:
            return False
    return False


def pick_runner_ups(candidates: Iterable[Trend], n: int, taken: Iterable[Trend] = (),
                    min_sources: int = 2) -> list[Trend]:
    """Best runner-ups to fill a quiet report: at least `min_sources` different sources (one batch of
    filings or one conference's papers doesn't count), not a vague word, and not a fragment or
    superset of a trend already listed ('American Graves Protection' vs the full act name)."""
    if n <= 0:
        return []
    kept: list[Trend] = list(taken)
    out: list[Trend] = []
    for t in rank_trends(candidates):
        if len(set(t.sources)) < min_sources or _generic(t.label):
            continue
        tok = _tokens(t.label)
        if any(tok <= _tokens(k.label) or _tokens(k.label) <= tok for k in kept):
            continue
        out.append(t)
        kept.append(t)
        if len(out) >= n:
            break
    return out
