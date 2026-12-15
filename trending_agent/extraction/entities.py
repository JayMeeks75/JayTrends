"""
trending_agent/extraction/entities.py

spaCy NER (ORG, PRODUCT, PERSON, EVENT ...) for English text, with a
capitalized-phrase fallback so the pipeline still works if the model isn't
installed yet (python -m spacy download en_core_web_sm).

    from trending_agent.extraction.entities import EntityExtractor
    ex = EntityExtractor()
    ex.extract_many(["Nvidia and OpenAI sign a deal in Paris"])
    -> [[("Nvidia", "ORG"), ("OpenAI", "ORG"), ("Paris", "GPE")]]

Also parses GDELT-style structured lines ("People: a; b", "Organizations: x").
"""
from __future__ import annotations

import re
import threading
from collections.abc import Iterable

from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)

# NORP (nationalities: "Russian", "American") left out - always present, rarely a trend by itself
KEEP_LABELS = {"ORG", "PRODUCT", "PERSON", "EVENT", "GPE", "WORK_OF_ART", "LAW", "FAC", "LOC"}
MODEL = "en_core_web_sm"

_STRUCTURED = re.compile(r"^(People|Organizations|Names):\s*(.+)$", re.MULTILINE)
_STRUCT_LABEL = {"People": "PERSON", "Organizations": "ORG", "Names": "MISC"}
# Fallback: runs of Capitalized words (allowing inner "of", "&", digits), e.g. "Bank of America", "GPT-5"
_CAPS = re.compile(r"\b(?:[A-Z][\w'’.\-]*[\w]|[A-Z]{2,}\d*)(?:\s+(?:of|de|&|for)?\s*(?:[A-Z][\w'’.\-]*[\w]|[A-Z]{2,}\d*|\d+))*")
_SENTENCE_START_STOP = {"The", "A", "An", "This", "That", "These", "Those", "How", "Why", "What", "When", "Where",
                        "Who", "Is", "Are", "Can", "Will", "Should", "Do", "Does", "Did", "I", "We", "You", "He",
                        "She", "It", "They", "My", "Our", "Your", "Here", "There", "Show", "Ask", "Tell"}


def structured_entities(text: str) -> list[tuple[str, str]]:
    out = []
    for kind, names in _STRUCTURED.findall(text or ""):
        for n in names.split(";"):
            n = n.strip()
            if len(n) >= 2:
                out.append((n.title() if n.islower() else n, _STRUCT_LABEL[kind]))
    return out


def fallback_entities(text: str) -> list[tuple[str, str]]:
    """Capitalized phrases, minus sentence-starting function words."""
    out: dict[str, None] = {}
    for m in _CAPS.finditer(text or ""):
        phrase = m.group(0).strip(" .-'’")
        words = phrase.split()
        while words and words[0] in _SENTENCE_START_STOP:
            words = words[1:]
        phrase = " ".join(words)
        if len(phrase) >= 2 and not phrase.isdigit():
            out[phrase] = None
    return [(p, "MISC") for p in out]


class EntityExtractor:
    _nlp = None
    _lock = threading.Lock()
    _tried = False

    def __init__(self, model: str = MODEL, use_spacy: bool = True) -> None:
        self.model = model
        self.use_spacy = use_spacy

    @classmethod
    def _load(cls, model: str):
        with cls._lock:
            if not cls._tried:
                cls._tried = True
                try:
                    import spacy
                    cls._nlp = spacy.load(model, disable=["parser", "lemmatizer", "attribute_ruler"])
                    log.debug("spaCy model %s loaded", model)
                except Exception as e:  # noqa: BLE001 - logged and reported
                    log.warning("spaCy model %s not available (%s) - using fallback entity finder. "
                                "Install: python -m spacy download %s", model, e, model)
            return cls._nlp

    @property
    def nlp(self):
        return self._load(self.model) if self.use_spacy else None

    @property
    def using_spacy(self) -> bool:
        return self.nlp is not None

    def extract_many(self, texts: Iterable[str], batch_size: int = 128) -> list[list[tuple[str, str]]]:
        texts = [t or "" for t in texts]
        results = [structured_entities(t) for t in texts]
        plain = [_STRUCTURED.sub("", t).strip() for t in texts]
        nlp = self.nlp
        if nlp is not None:
            for i, doc in enumerate(nlp.pipe((p[:2000] for p in plain), batch_size=batch_size)):
                ents: dict[str, str] = {}
                for e in doc.ents:
                    if e.label_ in KEEP_LABELS:
                        name = e.text.strip(" .,:;'’\"")
                        name = re.sub(r"^(the|The)\s+", "", name)
                        if len(name) >= 2 and not name.isdigit():
                            ents.setdefault(name, e.label_)
                results[i] += list(ents.items())
        else:
            for i, p in enumerate(plain):
                results[i] += fallback_entities(p)
        return results
