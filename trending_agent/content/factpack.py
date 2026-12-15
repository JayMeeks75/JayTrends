"""
trending_agent/content/factpack.py

Everything a draft may say about one trend, in one place. The LLM sees only this,
and the guard checks drafts against it (every link and number must come from here).

    pack = build_factpack(db, trend, day)
    pack.prompt_text()     # numbered headlines + facts for the prompt
    pack.allowed_numbers() # numbers a draft may use
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

# briefing angle text ("Search-led: ...") -> angle key used by config/content.yaml
ANGLE_PREFIX = {"search": "search", "news": "news", "conversation": "conversation", "policy": "policy",
                "shopping": "shopping", "developer": "developer", "research": "research", "market": "market",
                "culture": "culture", "jobs": "jobs", "local": "local"}
CATEGORY_ANGLE = {"search": "search", "news": "news", "social": "conversation", "government": "policy",
                  "commerce": "shopping", "developer": "developer", "academic": "research", "finance": "market",
                  "charts": "culture", "jobs_economy": "jobs", "local_events": "local", "reviews": "shopping"}

_NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?%?")


def norm_number(tok: str) -> str:
    """'1,234' -> '1234', '+62%' -> '62', '3.0' -> '3'."""
    s = tok.strip().lstrip("+-").rstrip("%").replace(",", "")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def numbers_in(text: str) -> set[str]:
    return {norm_number(m.group(0)) for m in _NUM.finditer(text or "")}


@dataclass
class Headline:
    n: int
    title: str
    url: str
    source: str
    category: str
    published: str = ""


@dataclass
class FactPack:
    trend_id: str
    label: str
    day: date
    score: float
    stage: str
    outlook: str
    angle: str
    categories: list[str]
    sources: list[str]
    provisional: bool = False
    what: str = ""
    why_now: str = ""
    angle_text: str = ""
    watch_next: str = ""
    risk: str = ""
    confidence: str = "medium"
    note_method: str = "fallback"                           # llm notes are prose; fallback notes are stats lines
    related: list[str] = field(default_factory=list)
    spread: list[str] = field(default_factory=list)
    facts: dict[str, str] = field(default_factory=dict)      # label -> value, e.g. "mentions in 24 h": "52"
    headlines: list[Headline] = field(default_factory=list)

    # ------------------------------------------------------------- helpers
    def url_for(self, n: int) -> str:
        for h in self.headlines:
            if h.n == n:
                return h.url
        return ""

    def urls(self) -> set[str]:
        return {h.url for h in self.headlines if h.url}

    def allowed_numbers(self) -> set[str]:
        text = " ".join([self.what, self.why_now, self.watch_next, self.risk, self.label,
                         *self.facts.keys(), *self.facts.values(), *(h.title for h in self.headlines)])
        nums = numbers_in(text)
        nums |= {str(i) for i in range(11)}                       # list numbering, "3 things" ...
        nums |= {str(self.day.year), str(self.day.year - 1), str(self.day.year + 1), str(self.day.day)}
        return nums

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d

    def prompt_text(self) -> str:
        lines = [f"TREND: {self.label}",
                 f"Stage: {self.stage}; outlook: {self.outlook or 'unknown'}; confidence: {self.confidence}"
                 + ("; early read (sources still building history)" if self.provisional else ""),
                 f"Categories: {', '.join(self.categories)}"]
        if self.spread:
            lines.append(f"Spread: {' -> '.join(self.spread)}")
        for k, v in (("What", self.what), ("Why now", self.why_now), ("Angle", self.angle_text),
                     ("Watch next", self.watch_next), ("Risk", self.risk)):
            if v:
                lines.append(f"{k}: {v}")
        if self.related:
            lines.append(f"Related terms: {', '.join(self.related[:8])}")
        if self.facts:
            lines.append("Numbers you may use (and no others):")
            lines += [f"- {k}: {v}" for k, v in self.facts.items()]
        lines.append("Headlines (cite as [n]):")
        lines += [f"[{h.n}] {h.title} - {h.source}" for h in self.headlines]
        return "\n".join(lines)


def angle_key(angle_text: str, trend: Trend) -> str:
    head = (angle_text or "").split(":", 1)[0].lower()
    for word, key in ANGLE_PREFIX.items():
        if head.startswith(word):
            return key
    spread = (trend.signals or {}).get("spread") or list(trend.categories)
    lead = str(spread[0]) if spread else "news"
    return CATEGORY_ANGLE.get(lead, "news")


def _note_for(db: Database, trend: Trend, day: date, items, now: datetime) -> dict:
    from trending_agent.intelligence.briefing import fallback_note
    try:
        rows = db.query("SELECT analysis FROM briefings WHERE day = ? AND trend_id = ?", [day, trend.trend_id])
    except Exception:  # noqa: BLE001 - older databases without the briefings table
        rows = []
    if rows:
        import json
        a = rows[0]["analysis"]
        a = json.loads(a) if isinstance(a, str) else (a or {})
        if a.get("what") or a.get("why_now"):
            return a
    return asdict(fallback_note(db, trend, items, now))


def _clean_title(s: str) -> str:
    return " ".join((s or "").split())[:200]


def load_evidence(db: Database, trend: Trend, limit: int, now: datetime) -> list:
    from trending_agent.intelligence.explain import evidence
    return evidence(db, trend, limit=limit, now=now)


def load_related(db: Database, trend: Trend) -> list[str]:
    from trending_agent.clustering.cluster import related_labels
    return list(related_labels(db, trend) or [])


def build_factpack(db: Database, trend: Trend, day: date | None = None, now: datetime | None = None,
                   max_headlines: int = 8) -> FactPack:
    now = now or datetime.now(UTC)
    day = day or now.date()
    items = [e for e in load_evidence(db, trend, max_headlines, now) if e.title and e.url]
    note = _note_for(db, trend, day, items, now)
    try:
        related = load_related(db, trend)
    except Exception:
        log.debug("related terms failed for %s", trend.trend_id, exc_info=True)
        related = []
    fc, sig = trend.forecast or {}, trend.signals or {}
    facts: dict[str, str] = {"trend score (0-100)": f"{trend.score:.0f}",
                             "sources carrying it": str(len(trend.sources)),
                             "categories": str(len(trend.categories))}
    if sig.get("observed_24h") is not None:
        facts["mentions in the last 24 h"] = f"{float(sig['observed_24h']):.0f}"
    if sig.get("expected_24h") is not None:
        facts["mentions expected in 24 h"] = f"{float(sig['expected_24h']):.1f}"
    if sig.get("lift") is not None:
        facts["times above normal"] = f"{float(sig['lift']):.0f}"
    if fc.get("growth_7d") is not None:
        facts["7-day growth forecast"] = f"{float(fc['growth_7d']) * 100:+.0f}%"
    headlines = [Headline(i, _clean_title(e.title), e.url, e.source.removeprefix("rss_"), str(e.category),
                          e.published_at.date().isoformat() if e.published_at else "")
                 for i, e in enumerate(items, 1)]
    angle_text = str(note.get("angle") or "")
    return FactPack(
        trend_id=trend.trend_id, label=trend.label, day=day, score=float(trend.score),
        stage=str(trend.lifecycle_stage), outlook=str(fc.get("outlook") or ""), angle=angle_key(angle_text, trend),
        categories=[str(c) for c in trend.categories], sources=[s.removeprefix("rss_") for s in trend.sources],
        provisional=bool(trend.provisional), what=str(note.get("what") or ""), why_now=str(note.get("why_now") or ""),
        angle_text=angle_text, watch_next=str(note.get("watch_next") or ""), risk=str(note.get("risk") or ""),
        confidence=str(note.get("confidence") or "medium"), note_method=str(note.get("method") or "fallback"),
        related=related,
        spread=[str(x) for x in (sig.get("spread") or [])], facts=facts, headlines=headlines)
