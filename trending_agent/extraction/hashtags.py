"""
trending_agent/extraction/hashtags.py

Hashtag and cashtag extraction.

    extract_hashtags("Loving #AIArt and #ai_art! $NVDA up")  -> [("#aiart", "hashtag"), ("#ai_art", "hashtag"), ("$NVDA", "cashtag")]
    split_hashtag("#MachineLearning")                        -> "Machine Learning"
"""
from __future__ import annotations

import re

_HASHTAG = re.compile(r"(?<![\w&/])#([^\W\d_][\w]{1,49})", re.UNICODE)
_CASHTAG = re.compile(r"(?<![\w$])\$([A-Z]{1,5})(?![\w])")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|_")


def extract_hashtags(text: str) -> list[tuple[str, str]]:
    """[(tag, kind)] unique in order. Hashtags lowercased; cashtags upper."""
    seen: dict[str, str] = {}
    for m in _HASHTAG.finditer(text or ""):
        seen.setdefault("#" + m.group(1).lower(), "hashtag")
    for m in _CASHTAG.finditer(text or ""):
        seen.setdefault("$" + m.group(1), "cashtag")
    return list(seen.items())


def split_hashtag(tag: str) -> str:
    """'#MachineLearning' -> 'Machine Learning' (best effort; lowercase tags stay one word)."""
    body = tag.lstrip("#$")
    return " ".join(p for p in _CAMEL.split(body) if p)
