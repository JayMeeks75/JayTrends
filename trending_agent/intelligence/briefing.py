"""
trending_agent/intelligence/briefing.py

The analyst layer: a short written briefing on the day's top trends.

    from trending_agent.intelligence.briefing import build_briefing
    b = build_briefing(db, trends)             # Briefing: headline, summary, watch list, one note per trend
    print(b.markdown())

For each trend (top `llm.briefing_trends`, default 10) the analyst writes:

    what        what the topic is, in plain words
    why_now     what changed: the event, release, filing or post behind the jump
    drivers     who / which sources are pushing it
    angle       how someone could use it: content, product, sales, investing watch, job market ...
    watch_next  the next sign that would confirm or kill it
    risk        why it might be noise or short-lived
    confidence  low | medium | high

Then one overall note: a headline, a 3-4 sentence summary and the three trends to watch.

With a local LLM (Ollama by default, see llm_client.py) the notes are written from the trend's
headlines, numbers, forecast and spread path, and the model is told to use nothing else.
Without one, the same fields are filled from rules, so the briefing always exists.

Notes are cached per trend per day in the `briefings` table and only rewritten when the
evidence changes (or with force=True), so the hourly scheduler doesn't keep the model busy.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend
from trending_agent.intelligence.explain import Evidence, evidence, why
from trending_agent.intelligence.llm_client import (
    LLMClient,
    LLMError,
    get_llm,
    llm_settings,
)
from trending_agent.intelligence.summarize import representative

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

OVERALL = "__overall__"                              # briefings row holding the day's headline
FIELDS = ("what", "why_now", "drivers", "angle", "watch_next", "risk", "confidence")

SYSTEM = ("You are a careful trend analyst writing a morning briefing. You use ONLY the facts given "
          "(headlines, numbers, sources). If something is not in them, say it is unclear. No hype, no emojis. "
          "You answer with a single JSON object and nothing else.")

TREND_PROMPT = """Trend: {label}
Stage: {stage}   Score: {score:.0f}/100   {provisional}
Numbers: {why}
Spread (first seen in): {spread}
Forecast: {outlook}, {growth} next 7 days, momentum {momentum} (confidence {fconf})
Sources: {sources}
Headlines:
{headlines}

Return JSON with these keys (each value one short sentence, under 30 words):
"what": what the topic is,
"why_now": what happened that made it jump now (from the headlines),
"drivers": who or which kinds of sources are pushing it,
"angle": one practical way someone could use this early (content, product, sales, investing watch, hiring),
"watch_next": the next signal that would confirm or kill this trend,
"risk": why it might be noise or short-lived,
"confidence": "low", "medium" or "high" that this is a real, lasting trend."""

OVERALL_PROMPT = """Today's top trends (score, stage, outlook, one-line note):
{lines}

Return JSON with keys:
"headline": the day in under 12 words,
"summary": 3-4 sentences on what is moving and what it has in common,
"watch": a list of the 3 trend names most worth watching, best first (copy names exactly)."""


# ------------------------------------------------------------- results ---

@dataclass
class TrendNote:
    trend_id: str
    label: str
    score: float
    stage: str
    method: str                                    # llm | fallback
    what: str = ""
    why_now: str = ""
    drivers: str = ""
    angle: str = ""
    watch_next: str = ""
    risk: str = ""
    confidence: str = "medium"
    outlook: str = ""
    provisional: bool = False


@dataclass
class Briefing:
    day: date
    headline: str = ""
    summary: str = ""
    watch: list[str] = field(default_factory=list)
    notes: list[TrendNote] = field(default_factory=list)
    method: str = "fallback"
    counts: dict[str, int] = field(default_factory=lambda: {"llm": 0, "fallback": 0, "cached": 0})

    def to_dict(self) -> dict:
        d = asdict(self)
        d["day"] = self.day.isoformat()
        return d

    def markdown(self) -> str:
        L = [f"# Analyst briefing — {self.day:%A, %B %d, %Y}", ""]
        if self.headline:
            L += [f"**{self.headline}**", ""]
        if self.summary:
            L += [self.summary, ""]
        if self.watch:
            L += ["**Watch:** " + " · ".join(self.watch), ""]
        for i, n in enumerate(self.notes, 1):
            badge = " _(day-one baseline)_" if n.provisional else ""
            L += [f"## {i}. {n.label} — {n.score:.0f}, {n.stage}{', ' + n.outlook if n.outlook else ''}{badge}", ""]
            for key, title in (("what", "What"), ("why_now", "Why now"), ("drivers", "Drivers"),
                               ("angle", "Angle"), ("watch_next", "Watch next"), ("risk", "Risk")):
                v = getattr(n, key)
                if v:
                    L.append(f"- **{title}:** {v}")
            L += [f"- **Confidence:** {n.confidence}", ""]
        L.append(f"_Written by {'a local LLM' if self.method == 'llm' else 'rules (no LLM running)'}; "
                 "facts come only from the collected headlines and counts._")
        return "\n".join(L)


# ------------------------------------------------------------- helpers ---

_JSON = re.compile(r"\{.*\}", re.DOTALL)


def parse_json(text: str) -> dict:
    """First JSON object in a model reply (tolerates code fences and chatter)."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    m = _JSON.search(text)
    if not m:
        raise ValueError("no JSON object in reply")
    return json.loads(m.group(0))


def _short(v: Any, words: int = 40) -> str:
    if isinstance(v, list):
        v = "; ".join(str(x) for x in v)
    s = " ".join(str(v or "").split()).strip().strip('"')
    w = s.split()
    return " ".join(w[:words]) + ("…" if len(w) > words else "")


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:+.0%}"


def _context(db: Database, t: Trend, items: list[Evidence], now: datetime) -> dict:
    fc = t.forecast or {}
    sig = t.signals or {}
    heads = "\n".join(f"- {e.title} ({e.source.removeprefix('rss_')}, {e.category})" for e in items[:10] if e.title)
    return {
        "label": t.label, "stage": t.lifecycle_stage, "score": t.score,
        "provisional": "(day-one: source history still filling in)" if t.provisional else "",
        "why": why(db, t, now=now), "spread": " → ".join(sig.get("spread") or t.categories) or "n/a",
        "outlook": fc.get("outlook", "unknown"), "growth": _pct(fc.get("growth_7d")),
        "momentum": fc.get("momentum") if fc.get("momentum") is not None else "n/a",
        "fconf": fc.get("confidence", "n/a"), "sources": ", ".join(s.removeprefix("rss_") for s in t.sources[:8]),
        "headlines": heads or "- (no headlines stored)",
    }


ANGLES = {
    "developer": "Developer-led: check repos, package downloads and docs now, before mainstream coverage.",
    "academic": "Research-led: early for products; useful for explainers and for watching which labs adopt it.",
    "finance": "Market-led: add to a watchlist and read the filings or price moves behind it before acting.",
    "government": "Policy-led: check who is affected and the comment or effective dates.",
    "commerce": "Shopping-led: compare listings and prices now; demand may move before supply.",
    "charts": "Culture-led: short window for content, reactions and merch-style ideas.",
    "search": "Search-led: people are looking it up; an explainer or guide answers that demand.",
    "social": "Conversation-led: join or summarize the discussion while it is still forming.",
    "news": "News-led: a timely explainer or local angle works best in the next day or two.",
    "jobs_economy": "Jobs-led: watch hiring posts and skills in demand.",
    "local_events": "Local: check whether it affects your area or plans.",
}


def fallback_note(db: Database, t: Trend, items: list[Evidence], now: datetime) -> TrendNote:
    fc, sig = t.forecast or {}, t.signals or {}
    rep = representative(items)
    spread = sig.get("spread") or list(t.categories)
    lead = spread[0] if spread else (t.categories[0] if t.categories else "news")
    outlook = fc.get("outlook", "")
    watch = {"accelerating": "Still accelerating tomorrow and a new category picking it up would confirm it.",
             "growing": "Another day of growth, or coverage in a new category, would confirm it.",
             "plateau": "A fresh development is needed; otherwise expect it to fade within days.",
             "cooling": "Likely past its peak; only a new development would revive it."}.get(
        outlook, "Watch whether it holds for a second day across more than one kind of source.")
    risk = "Day-one baseline: sources are still building their own history, so the size of the jump is rough." \
        if t.provisional else ("Carried by few sources; could be one story echoing." if len(t.sources) <= 3
                               else "Holiday, sports or one-off events often fade quickly.")
    conf = fc.get("confidence", 0.3)
    level = "high" if conf >= 0.6 and len(t.categories) >= 3 and not t.provisional else \
        "medium" if conf >= 0.3 or len(t.categories) >= 3 else "low"
    return TrendNote(
        t.trend_id, t.label, t.score, str(t.lifecycle_stage), "fallback",
        what=(f"{t.label}: “{rep.title[:140]}”" if rep else t.label),
        why_now=why(db, t, now=now),
        drivers=f"{', '.join(s.removeprefix('rss_') for s in t.sources[:5])} ({', '.join(t.categories)})",
        angle=ANGLES.get(lead, ANGLES["news"]), watch_next=watch, risk=risk, confidence=level,
        outlook=outlook, provisional=t.provisional)


def llm_note(db: Database, t: Trend, items: list[Evidence], llm: LLMClient, now: datetime) -> TrendNote:
    data = parse_json(llm.generate(TREND_PROMPT.format(**_context(db, t, items, now)), system=SYSTEM,
                                   max_tokens=420, json_mode=True))
    conf = str(data.get("confidence", "medium")).lower().strip()
    return TrendNote(t.trend_id, t.label, t.score, str(t.lifecycle_stage), "llm",
                     **{k: _short(data.get(k)) for k in FIELDS if k != "confidence"},
                     confidence=conf if conf in ("low", "medium", "high") else "medium",
                     outlook=(t.forecast or {}).get("outlook", ""), provisional=t.provisional)


def _overall_fallback(notes: list[TrendNote]) -> tuple[str, str, list[str]]:
    if not notes:
        return "Quiet day: nothing passed the tests", "No trend passed the spike and confirmation tests today.", []
    acc = [n for n in notes if n.outlook in ("accelerating", "growing")]
    cats: dict[str, int] = {}
    for n in notes:
        for c in re.findall(r"\(([^)]*)\)$", n.drivers)[:1]:
            for x in c.split(", "):
                cats[x] = cats.get(x, 0) + 1
    top_cat = max(cats, key=cats.get) if cats else "news"
    head = f"{notes[0].label} leads; {len(acc)} of {len(notes)} trends still climbing"
    summ = (f"{len(notes)} trends passed today. {notes[0].label} scores highest ({notes[0].score:.0f}). "
            f"Most activity is in {top_cat}. "
            + (f"Still climbing: {', '.join(n.label for n in acc[:4])}." if acc else "Most are flat or cooling."))
    ranked = sorted(notes, key=lambda n: ({"accelerating": 0, "growing": 1}.get(n.outlook, 2), -n.score))
    return head, summ, [n.label for n in ranked[:3]]


# --------------------------------------------------------------- build ---

def _sig(items: list[Evidence], t: Trend) -> str:
    return "|".join(sorted(e.id for e in items))[:1500] + f"|{t.lifecycle_stage}|{round(t.score)}"


def build_briefing(db: Database, trends: list[Trend], day: date | None = None, limit: int | None = None,
                   llm: LLMClient | None | bool = True, force: bool = False, now: datetime | None = None,
                   progress: bool = False) -> Briefing:
    cfg = llm_settings()
    limit = limit or int(cfg.get("briefing_trends", 10))
    now = now or datetime.now(UTC)
    day = day or now.date()
    if llm is True:
        client = get_llm()
        llm = client if client is not None and client.available() else None
    elif llm is False:
        llm = None
    out = Briefing(day=day, method="llm" if llm else "fallback")
    cached = {r["trend_id"]: r for r in db.query("SELECT trend_id, method, analysis FROM briefings WHERE day = ?",
                                                    [day])}
    todo = trends[:limit]
    bar = task = None
    if progress and todo:
        from trending_agent.core.progress import make_progress
        bar = make_progress(transient=True)
        task = bar.add_task("Briefing", total=len(todo) + 1)
        bar.start()
    try:
        for t in todo:
            if bar:
                bar.update(task, description=f"Briefing {t.label[:18]}")
            items = evidence(db, t, limit=10, now=now)
            sig = _sig(items, t)
            hit = cached.get(t.trend_id)
            prev = json.loads(hit["analysis"]) if hit and isinstance(hit["analysis"], str) else (hit or {}).get("analysis")
            if not force and prev and prev.get("_sig") == sig and (hit["method"] == "llm" or llm is None):
                note = TrendNote(**{k: v for k, v in prev.items() if not k.startswith("_")})
                out.counts["cached"] += 1
            else:
                note = None
                if llm is not None and items:
                    try:
                        note = llm_note(db, t, items, llm, now)
                    except (LLMError, ValueError, TypeError) as e:
                        log.warning("briefing LLM failed for %s: %s", t.label, e)
                if note is None:
                    note = fallback_note(db, t, items, now)
                out.counts[note.method] += 1
                db.execute("INSERT INTO briefings VALUES (?,?,?,?,?) ON CONFLICT (day, trend_id) DO UPDATE SET "
                           "method = excluded.method, analysis = excluded.analysis, created_at = excluded.created_at",
                           [day, t.trend_id, note.method, json.dumps({**asdict(note), "_sig": sig}), now])
            out.notes.append(note)
            if bar:
                bar.advance(task)
        if bar:
            bar.update(task, description="Briefing overview")
        head = summ = ""
        watch: list[str] = []
        if llm is not None and out.notes:
            lines = "\n".join(f"- {n.label} ({n.score:.0f}, {n.stage}, {n.outlook or 'n/a'}): {n.why_now or n.what}"
                              for n in out.notes)
            try:
                data = parse_json(llm.generate(OVERALL_PROMPT.format(lines=lines), system=SYSTEM, max_tokens=360,
                                               json_mode=True))
                head, summ = _short(data.get("headline"), 14), _short(data.get("summary"), 90)
                names = {n.label.lower(): n.label for n in out.notes}
                watch = [names[w.lower()] for w in (data.get("watch") or []) if isinstance(w, str)
                         and w.lower() in names][:3]
            except (LLMError, ValueError, TypeError) as e:
                log.warning("briefing overview failed: %s", e)
        if not head or not summ:
            head, summ, fb_watch = _overall_fallback(out.notes)
            watch = watch or fb_watch
        out.headline, out.summary, out.watch = head, summ, watch or [n.label for n in out.notes[:3]]
        db.execute("INSERT INTO briefings VALUES (?,?,?,?,?) ON CONFLICT (day, trend_id) DO UPDATE SET "
                   "method = excluded.method, analysis = excluded.analysis, created_at = excluded.created_at",
                   [day, OVERALL, "llm" if (llm is not None and head) else "fallback",
                    json.dumps({"headline": head, "summary": summ, "watch": out.watch}), now])
        if out.counts["llm"] == 0 and not (llm and out.counts["cached"]):
            out.method = "fallback"
        if bar:
            bar.advance(task)
    finally:
        if bar:
            bar.stop()
    return out


def load_briefing(db: Database, day: date | None = None) -> dict:
    """Stored briefing for a day, or the latest one: {day, headline, summary, watch, method, notes}."""
    if day is None:
        day = db.scalar("SELECT max(day) FROM briefings")
        if day is None:
            return {}
    rows = db.query("SELECT trend_id, method, analysis FROM briefings WHERE day = ?", [day])
    out: dict[str, Any] = {"day": day.isoformat(), "headline": "", "summary": "", "watch": [], "method": "fallback",
                           "notes": []}
    for r in rows:
        a = json.loads(r["analysis"]) if isinstance(r["analysis"], str) else r["analysis"]
        if r["trend_id"] == OVERALL:
            out.update({k: a.get(k) for k in ("headline", "summary", "watch")}, method=r["method"])
        else:
            out["notes"].append({k: v for k, v in a.items() if not k.startswith("_")})
    out["notes"].sort(key=lambda n: -float(n.get("score") or 0))
    return out
