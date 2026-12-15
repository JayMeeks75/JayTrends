"""
trending_agent/processing/spam_filter.py

Blocklist + heuristics. Drops spam before it is counted.

    from trending_agent.processing.spam_filter import SpamFilter
    sf = SpamFilter()                          # reads config/blocklist.yaml
    kept, dropped = sf.filter(signals)
    sf.stats                                   # {"blocklist": 3, "hashtag_spam": 1, ...}

Rules (each counted in stats):
  blocklist     title/text matches drop_signals
  domain        url on a blocked domain
  hashtag_spam  more than MAX_HASHTAGS hashtags
  shouting      long title that is mostly CAPITALS
  repeated      the same character 8+ times in a row ("!!!!!!!!", "loooooool")
  link_farm     text is mostly links (3 or more)
  empty         no real words left
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from urllib.parse import urlsplit

from trending_agent.core.models import Signal

MAX_HASHTAGS = 10
_HASHTAG = re.compile(r"(?<!\w)#\w+", re.UNICODE)
_URL = re.compile(r"https?://\S+")
_WORD = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
_REPEAT = re.compile(r"(.)\1{7,}")


def compile_patterns(items: Iterable[str]) -> list[re.Pattern]:
    """'re:<regex>' entries as-is; plain text as a case-insensitive whole-phrase match."""
    out = []
    for item in items or []:
        item = str(item).strip()
        if not item:
            continue
        if item.startswith("re:"):
            out.append(re.compile(item[3:], re.IGNORECASE))
        else:
            out.append(re.compile(rf"(?<!\w){re.escape(item)}(?!\w)", re.IGNORECASE))
    return out


class SpamFilter:
    def __init__(self, config: dict | None = None) -> None:
        if config is None:
            from trending_agent.core.config import load_yaml
            config = load_yaml("blocklist", default={})
        self.patterns = compile_patterns(config.get("drop_signals", []))
        self.domains = [d.lower().strip() for d in config.get("domains", []) if d]
        self.stats: Counter = Counter()

    def _blocked_domain(self, url: str) -> bool:
        if not url or not self.domains:
            return False
        try:
            parts = urlsplit(url.lower())
        except ValueError:
            return False
        host = (parts.hostname or "").removeprefix("www.")
        full = host + parts.path
        return any(full == d or full.startswith(d.rstrip("/") + "/") or host == d or host.endswith("." + d)
                   for d in self.domains)

    def reason(self, s: Signal) -> str | None:
        """Why this signal is spam, or None if it's fine."""
        title, text = s.title or "", s.text or ""
        blob = f"{title}\n{text}"
        if any(p.search(blob) for p in self.patterns):
            return "blocklist"
        if self._blocked_domain(s.url):
            return "domain"
        if len(_HASHTAG.findall(blob)) > MAX_HASHTAGS:
            return "hashtag_spam"
        letters = [c for c in title if c.isalpha()]
        if len(letters) >= 20 and sum(c.isupper() for c in letters) / len(letters) > 0.8:
            return "shouting"
        if _REPEAT.search(title):
            return "repeated"
        if text:
            links = _URL.findall(text)
            link_chars = sum(len(m) for m in links)
            if len(links) >= 3 and len(text) > 80 and link_chars / len(text) > 0.6:
                return "link_farm"
        if not _WORD.search(title) and not _WORD.search(text) and not s.url:
            return "empty"
        return None

    def filter(self, signals: Iterable[Signal]) -> tuple[list[Signal], int]:
        kept, dropped = [], 0
        for s in signals:
            r = self.reason(s)
            if r:
                self.stats[r] += 1
                dropped += 1
            else:
                kept.append(s)
        return kept, dropped
