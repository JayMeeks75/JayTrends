"""
trending_agent/extraction/pipeline.py

Signals -> terms per signal. Combines entities, keywords, hashtags and
(for sources where the title IS the topic) the title itself, then
canonicalizes and drops ignored terms.

    from trending_agent.extraction.pipeline import TermExtractor
    tx = TermExtractor()
    per_signal = tx.extract(signals, title_is_term={"wikipedia_top"})
    # -> list[list[ExtractedTerm]] (same order as signals, each term once per signal)

Weights (how much one mention counts in weighted_count):
  topic 1.0 (title-is-term sources) | entity 1.0 | hashtag 0.8 | cashtag 0.8 | keyword 0.5
multiplied by the source's `weight` from its YAML entry.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from trending_agent.core.models import Signal
from trending_agent.extraction.canonicalize import Canonicalizer
from trending_agent.extraction.entities import EntityExtractor
from trending_agent.extraction.hashtags import extract_hashtags
from trending_agent.extraction.keywords import extract_keywords
from trending_agent.processing.spam_filter import compile_patterns

KIND_WEIGHT = {"topic": 1.0, "entity": 1.0, "hashtag": 0.8, "cashtag": 0.8, "keyword": 0.5}
KIND_RANK = {"topic": 0, "entity": 1, "cashtag": 2, "hashtag": 3, "keyword": 4}
MAX_TERMS_PER_SIGNAL = 15
_URLS = re.compile(r"https?://\S+")


@dataclass(frozen=True)
class ExtractedTerm:
    term_id: str
    label: str
    kind: str
    weight: float


class TermExtractor:
    def __init__(self, canonicalizer: Canonicalizer | None = None, entities: EntityExtractor | None = None,
                 strip_patterns: list[str] | None = None, keywords: bool = True) -> None:
        self.canon = canonicalizer or Canonicalizer()
        self.entities = entities or EntityExtractor()
        if strip_patterns is None:
            from trending_agent.core.config import load_yaml
            strip_patterns = load_yaml("blocklist", default={}).get("strip_text", [])
        self.strip = compile_patterns(strip_patterns)
        self.use_keywords = keywords

    def _clean(self, s: Signal) -> str:
        text = f"{s.title}. {s.text[:600]}" if s.text else s.title
        text = _URLS.sub(" ", text)
        for p in self.strip:
            text = p.sub(" ", text)
        return text.strip()

    def extract(self, signals: list[Signal], title_is_term: Iterable[str] = (),
                source_weights: dict[str, float] | None = None) -> list[list[ExtractedTerm]]:
        title_sources = set(title_is_term)
        source_weights = source_weights or {}
        texts = [self._clean(s) for s in signals]
        english = [i for i, s in enumerate(signals) if s.lang in ("en", "und")]
        ents_all: list[list[tuple[str, str]]] = [[] for _ in signals]
        for i, ents in zip(english, self.entities.extract_many([texts[i] for i in english]), strict=False):
            ents_all[i] = ents

        out: list[list[ExtractedTerm]] = []
        for i, s in enumerate(signals):
            raw: list[tuple[str, str]] = []
            if s.source in title_sources and s.title:
                raw.append((s.title, "topic"))
            raw += [(name, "entity") for name, _label in ents_all[i]]
            raw += [(tag, kind) for tag, kind in extract_hashtags(f"{s.title} {s.text}")]
            if self.use_keywords and s.source not in title_sources:
                lang = s.lang if s.lang not in ("und", "") else "en"
                raw += [(kw, "keyword") for kw in extract_keywords(texts[i], lang=lang)]
            out.append(self._finish(raw, source_weights.get(s.source, 1.0)))
        return out

    def _finish(self, raw: list[tuple[str, str]], source_weight: float) -> list[ExtractedTerm]:
        best: dict[str, ExtractedTerm] = {}
        for text, kind in raw:
            hit = self.canon.canonical(text)
            if not hit:
                continue
            term_id, label = hit
            if len(term_id) < 2 or self.canon.is_ignored(term_id) or term_id.isdigit():
                continue
            if kind == "keyword" and len(term_id) < 3:
                continue
            cur = best.get(term_id)
            if cur is None or KIND_RANK[kind] < KIND_RANK[cur.kind]:
                best[term_id] = ExtractedTerm(term_id, label, kind, round(KIND_WEIGHT[kind] * source_weight, 3))
        # keywords that are just part of an entity already found add nothing
        entity_ids = [t for t, x in best.items() if x.kind in ("entity", "topic")]
        terms = [x for t, x in best.items()
                 if not (x.kind == "keyword" and any(t != e and t in e.split() for e in entity_ids))]
        terms.sort(key=lambda x: KIND_RANK[x.kind])
        return terms[:MAX_TERMS_PER_SIGNAL]
