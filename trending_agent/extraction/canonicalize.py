"""
trending_agent/extraction/canonicalize.py

Merge spelling variants via alias table.

    from trending_agent.extraction.canonicalize import term_key, Canonicalizer
    term_key("The GPT-5's")              -> "gpt 5"
    c = Canonicalizer()                  # config/aliases.yaml + watchlists.yaml aliases
    c.canonical("LLMs")                  -> ("large language model", "large language model")
    c.canonical("Some New Thing")        -> ("some new thing", "Some New Thing")
    c.is_ignored("breaking news")        -> True   (config/blocklist.yaml ignore_terms)

term_id = normalized key (stable, used in the DB); label = display form.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_SEP = re.compile(r"[\-_./·•–—:]+")
_PUNCT = re.compile(r"[^\w\s+#&]", re.UNICODE)
_WS = re.compile(r"\s+")
_POSSESSIVE = re.compile(r"['’]s\b", re.IGNORECASE)
_LEADING = re.compile(r"^(the|a|an)\s+", re.IGNORECASE)
_BRACKETS = re.compile(r"[\[\]{}]")


@lru_cache(maxsize=100_000)
def term_key(text: str) -> str:
    """Lowercase, NFKC, no possessive/leading article, separators -> space."""
    s = unicodedata.normalize("NFKC", text or "").strip()
    s = _POSSESSIVE.sub("", s)
    s = _SEP.sub(" ", s)
    s = _PUNCT.sub("", s)
    s = _WS.sub(" ", s).strip().lower()
    s = _LEADING.sub("", s)
    return s[:120]


def _compact(key: str) -> str:
    """'gpt 5' -> 'gpt5' so 'GPT5' and 'GPT-5' meet."""
    return key.replace(" ", "")


class Canonicalizer:
    def __init__(self, aliases: dict | None = None, watchlists: dict | None = None,
                 ignore: list[str] | None = None) -> None:
        if aliases is None or watchlists is None or ignore is None:
            from trending_agent.core.config import load_yaml
            aliases = load_yaml("aliases", default={}) if aliases is None else aliases
            watchlists = load_yaml("watchlists", default={}) if watchlists is None else watchlists
            ignore = load_yaml("blocklist", default={}).get("ignore_terms", []) if ignore is None else ignore

        self._map: dict[str, tuple[str, str]] = {}      # key or compact key -> (term_id, label)
        for label, others in (aliases or {}).items():
            self.add(str(label), [str(o) for o in (others or [])])
        for group in ("terms", "brands"):
            for entry in (watchlists or {}).get(group, []) or []:
                if isinstance(entry, dict) and entry.get("term"):
                    self.add(str(entry["term"]), [str(a) for a in entry.get("aliases", []) or []])
                elif isinstance(entry, str):
                    self.add(entry, [])
        self.ignored = {term_key(t) for t in (ignore or []) if t}

    def add(self, label: str, aliases: list[str]) -> None:
        canon_id = term_key(label)
        if not canon_id:
            return
        existing = self._map.get(canon_id)
        if existing and existing[0] != canon_id:  # label already an alias of something else
            canon_id, label = existing
        target = (canon_id, label)
        for name in [label, *aliases]:
            k = term_key(name)
            if not k:
                continue
            self._map.setdefault(k, target)
            self._map.setdefault(_compact(k), target)

    def canonical(self, text: str) -> tuple[str, str] | None:
        """(term_id, label) or None if empty."""
        k = term_key(text)
        if not k:
            return None
        hit = self._map.get(k) or self._map.get(_compact(k))
        if hit:
            return hit
        label = _BRACKETS.sub(" ", unicodedata.normalize("NFKC", text))   # "[Emergencias] Journal" fragments
        return k, _WS.sub(" ", label).strip(" .,:;!?'\"")[:120]

    def is_ignored(self, term_id: str) -> bool:
        return term_id in self.ignored

    def __len__(self) -> int:
        return len(self._map)
