"""
trending_agent/processing/language.py

Language detection (langdetect, seeded so results are repeatable).

    from trending_agent.processing.language import detect, fill_languages
    detect("Das ist ein Test")          -> "de"
    signals = fill_languages(signals)   # only signals with lang == "und" are checked

Texts shorter than MIN_CHARS return "und" - detection is unreliable on a few words.
"""
from __future__ import annotations

from collections.abc import Iterable

from langdetect import DetectorFactory, LangDetectException, detect_langs

from trending_agent.core.models import Signal

DetectorFactory.seed = 0  # deterministic
MIN_CHARS = 25
MIN_PROB = 0.80


def detect(text: str, min_prob: float = MIN_PROB) -> str:
    """ISO 639-1 code, or 'und' if unsure."""
    text = (text or "").strip()
    if len(text) < MIN_CHARS:
        return "und"
    try:
        best = detect_langs(text[:1000])[0]
    except LangDetectException:
        return "und"
    if best.prob < min_prob:
        return "und"
    code = best.lang.split("-")[0].lower()
    return "zh" if code.startswith("zh") else code


def fill_languages(signals: Iterable[Signal]) -> list[Signal]:
    """Set lang on signals that don't have one."""
    out = []
    for s in signals:
        if s.lang in ("", "und"):
            lang = detect(f"{s.title}. {s.text}")
            if lang != "und":
                s = s.model_copy(update={"lang": lang})
        out.append(s)
    return out
