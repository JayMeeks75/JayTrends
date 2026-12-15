"""
trending_agent/extraction/sentiment.py

Optional sentiment (off by default): a -1..+1 score per English item, stored as
metrics.sentiment. Reports then show whether talk about a trend is mostly positive
or negative ("mood"), which helps tell a product launch from a scandal.

Turn on in settings.yaml:
    collect:
      sentiment: true

Uses VADER if installed (pip install vaderSentiment; better with slang and emoji),
otherwise a small built-in word list with negation ("not good") and intensifiers
("very bad"). Either way it's a rough signal: treat it as a hint, not a measurement.

    from trending_agent.extraction.sentiment import score, add_sentiment
    score("Huge recall after battery fires")   -> -0.6
    signals = add_sentiment(signals)
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from trending_agent.core.models import Signal

POSITIVE = {
    "good": 1, "great": 2, "excellent": 2, "amazing": 2, "awesome": 2, "best": 2, "better": 1, "love": 2,
    "loved": 2, "like": 0.5, "win": 1.5, "wins": 1.5, "won": 1.5, "success": 1.5, "successful": 1.5,
    "record": 1, "surge": 1, "surges": 1, "soar": 1.5, "soars": 1.5, "rally": 1, "rallies": 1, "gain": 1,
    "gains": 1, "growth": 1, "grow": 1, "boost": 1, "boosts": 1, "breakthrough": 2, "launch": 0.5,
    "launches": 0.5, "innovative": 1.5, "improve": 1, "improved": 1, "improves": 1, "beat": 1, "beats": 1,
    "strong": 1, "stronger": 1, "upgrade": 1, "approved": 1, "approval": 1, "celebrate": 1.5, "happy": 1.5,
    "hope": 1, "hopeful": 1, "recover": 1, "recovery": 1, "safe": 1, "praise": 1.5, "praised": 1.5,
    "free": 0.5, "easy": 1, "fast": 0.5, "fun": 1.5, "beautiful": 1.5, "impressive": 1.5, "exciting": 1.5,
    "thrilled": 2, "wonderful": 2, "perfect": 2, "favorite": 1.5, "recommend": 1.5, "profit": 1, "profits": 1,
    "peace": 1.5, "deal": 0.5, "agreement": 0.5, "rescue": 1, "rescued": 1, "cure": 1.5,
}
NEGATIVE = {
    "bad": 1.5, "worse": 1.5, "worst": 2, "terrible": 2, "awful": 2, "horrible": 2, "hate": 2, "fail": 1.5,
    "fails": 1.5, "failed": 1.5, "failure": 1.5, "crash": 2, "crashes": 2, "crashed": 2, "plunge": 1.5,
    "plunges": 1.5, "drop": 1, "drops": 1, "fall": 1, "falls": 1, "fell": 1, "decline": 1, "declines": 1,
    "loss": 1.5, "losses": 1.5, "lose": 1, "loses": 1, "lost": 1, "cut": 0.5, "cuts": 0.5, "layoff": 1.5,
    "layoffs": 1.5, "fired": 1.5, "recall": 1.5, "recalls": 1.5, "recalled": 1.5, "lawsuit": 1.5, "sued": 1.5,
    "sues": 1.5, "fraud": 2, "scam": 2, "scandal": 2, "breach": 2, "hack": 1.5, "hacked": 2, "leak": 1.5,
    "leaked": 1.5, "outage": 1.5, "down": 0.5, "bug": 1, "bugs": 1, "broken": 1.5, "problem": 1,
    "problems": 1, "issue": 0.5, "issues": 0.5, "risk": 1, "risks": 1, "warning": 1, "warns": 1, "threat": 1.5,
    "crisis": 2, "war": 2, "attack": 2, "attacks": 2, "killed": 2.5, "dead": 2, "death": 2, "deaths": 2,
    "dies": 2, "died": 2, "injured": 1.5, "fire": 1, "fires": 1, "flood": 1.5, "storm": 1, "shortage": 1.5,
    "ban": 1, "banned": 1.5, "fine": 0.5, "fined": 1.5, "delay": 1, "delayed": 1, "slow": 0.5, "angry": 1.5,
    "anger": 1.5, "fear": 1.5, "fears": 1.5, "worried": 1.5, "concern": 1, "concerns": 1, "controversy": 1.5,
    "backlash": 1.5, "criticism": 1.5, "criticized": 1.5, "disappointing": 1.5, "disappointed": 1.5,
    "expensive": 1, "inflation": 0.5, "recession": 2, "bankrupt": 2.5, "bankruptcy": 2.5, "toxic": 2,
    "dangerous": 2, "deadly": 2.5, "sad": 1.5, "tragic": 2, "collapse": 2, "collapses": 2,
}
NEGATORS = {"not", "no", "never", "without", "hardly", "isn't", "wasn't", "aren't", "don't", "doesn't",
            "didn't", "won't", "can't", "cannot", "nothing", "neither", "nor"}
BOOST = {"very": 1.4, "really": 1.3, "extremely": 1.6, "so": 1.2, "super": 1.4, "huge": 1.4, "massive": 1.5,
         "major": 1.3, "totally": 1.4, "completely": 1.4, "slightly": 0.6, "somewhat": 0.7}
_WORD = re.compile(r"[a-z']+")


@lru_cache(maxsize=1)
def _vader():
    try:
        from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
        return SentimentIntensityAnalyzer()
    except ImportError:
        return None


def lexicon_score(text: str) -> float:
    words = _WORD.findall((text or "").lower())
    total, hits = 0.0, 0
    for i, w in enumerate(words):
        v = POSITIVE.get(w, 0.0) - NEGATIVE.get(w, 0.0)
        if not v:
            continue
        window = words[max(0, i - 3):i]
        if any(x in NEGATORS for x in window):
            v = -v * 0.75
        for x in window[-1:]:
            v *= BOOST.get(x, 1.0)
        total += v
        hits += 1
    if not hits:
        return 0.0
    return max(-1.0, min(1.0, total / (abs(total) + 2.5)))        # squash to -1..1


def score(text: str) -> float:
    v = _vader()
    if v is not None:
        return round(v.polarity_scores(text or "")["compound"], 3)
    return round(lexicon_score(text), 3)


def add_sentiment(signals: Iterable[Signal]) -> list[Signal]:
    """Adds metrics.sentiment to English items; others are left alone."""
    out = []
    for s in signals:
        if s.lang in ("en", "und") and (s.title or s.text):
            s = s.model_copy(update={"metrics": {**s.metrics, "sentiment": score(f"{s.title}. {s.text[:500]}")}})
        out.append(s)
    return out


def mood(values: Iterable[float]) -> str:
    """Label for an average score: positive / negative / mixed / neutral."""
    vals = [v for v in values if v is not None]
    if not vals:
        return ""
    avg = sum(vals) / len(vals)
    pos = sum(1 for v in vals if v > 0.2) / len(vals)
    neg = sum(1 for v in vals if v < -0.2) / len(vals)
    if avg > 0.15:
        return "positive"
    if avg < -0.15:
        return "negative"
    return "mixed" if pos > 0.25 and neg > 0.25 else "neutral"
