"""
trending_agent/extraction/keywords.py

YAKE n-gram keywords (unsupervised, works per document, many languages).

    from trending_agent.extraction.keywords import extract_keywords
    extract_keywords("Solid-state battery startup raises $200M to scale production", lang="en")
    -> ["solid-state battery startup", "scale production", ...]
"""
from __future__ import annotations

import re
import threading
from functools import lru_cache

import yake

YAKE_LANGS = {"ar", "bg", "br", "cz", "da", "de", "el", "en", "es", "et", "fa", "fi", "fr", "hi",
              "hr", "hu", "hy", "id", "it", "ja", "lt", "lv", "nl", "no", "pl", "pt", "ro", "ru", "sk",
              "sl", "sv", "tr", "uk", "zh"}
_NUMERIC = re.compile(r"^[\d\s.,%$€£:/+-]+$")
_local = threading.local()


@lru_cache(maxsize=64)
def _settings(lang: str, n: int, top: int) -> tuple:
    return (lang if lang in YAKE_LANGS else "en", n, top)


def _extractor(lang: str, n: int, top: int) -> yake.KeywordExtractor:
    key = _settings(lang, n, top)
    cache = getattr(_local, "cache", None)
    if cache is None:
        cache = _local.cache = {}
    if key not in cache:
        cache[key] = yake.KeywordExtractor(lan=key[0], n=n, top=top, dedupLim=0.8, windowsSize=1)
    return cache[key]


def extract_keywords(text: str, lang: str = "en", n: int = 3, top: int = 5, max_score: float = 0.5) -> list[str]:
    """Top keyphrases (lower YAKE score = better). Numbers and 1-2 letter tokens dropped."""
    text = (text or "").strip()
    if len(text) < 12:
        return []
    try:
        pairs = _extractor(lang, n, top).extract_keywords(text[:3000])
    except Exception:  # noqa: BLE001 - YAKE can fail on odd input; keywords are optional
        return []
    out = []
    for kw, score in pairs:
        kw = kw.strip(" .,:;!?'\"()[]")
        if score > max_score or len(kw) < 3 or _NUMERIC.match(kw):
            continue
        out.append(kw)
    return out
