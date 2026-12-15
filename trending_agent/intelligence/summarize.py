"""
trending_agent/intelligence/summarize.py

"What is this trend and why now" - one sentence per trend for the report, alerts and API.

    from trending_agent.intelligence.summarize import summarize_trends
    n = summarize_trends(db, trends)           # fills trend.summary and saves it

With a local LLM (Ollama) the sentence is written from the trend's headlines. Without
one (or if it fails) a plain summary is built instead: the most representative
headline plus where it's showing up. Either way every trend gets a line.

Summaries are cached: a trend is only re-summarized when it has new evidence or its
summary is older than `refresh_hours` (settings.yaml -> llm.refresh_hours, default 12),
so a scheduler running hourly doesn't keep the model busy.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend
from trending_agent.intelligence.explain import Evidence, evidence
from trending_agent.intelligence.llm_client import (
    LLMClient,
    LLMError,
    get_llm,
    llm_settings,
)

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

SYSTEM = ("You are a trend analyst. You write one plain, factual sentence. You never invent facts that are "
          "not in the headlines. No hype words, no emojis, no quotes, no preamble.")
PROMPT = """Topic: {label}
Seen in: {where}
Recent headlines:
{headlines}

In ONE sentence of at most 30 words, say what this topic is and why it is getting attention right now.
If the headlines don't make it clear, start with "Unclear:" and say what they have in common."""

_WORD = re.compile(r"[a-z0-9]{3,}")
STATE_KEY = "summary:{tid}"


def _clean(text: str) -> str:
    text = (text or "").strip().strip('"').strip()
    text = re.sub(r"^(sure|here is|here's)[^:]*:\s*", "", text, flags=re.IGNORECASE)
    text = text.splitlines()[0] if text else ""
    words = text.split()
    if len(words) > 45:
        text = " ".join(words[:45]).rstrip(",;:") + "…"
    return text


def representative(items: list[Evidence]) -> Evidence | None:
    """The headline sharing the most words with the others (the 'centre' of the story)."""
    titled = [e for e in items if e.title]
    if not titled:
        return None
    bags = [set(_WORD.findall(e.title.lower())) for e in titled]
    best, best_score = titled[0], -1.0
    for i, b in enumerate(bags):
        score = sum(len(b & o) / (len(b | o) or 1) for j, o in enumerate(bags) if j != i)
        if score > best_score:
            best, best_score = titled[i], score
    return best


def fallback_summary(trend: Trend, items: list[Evidence]) -> str:
    where = ", ".join(trend.categories) or "several sources"
    rep = representative(items)
    if rep is None:
        return f"Rising in {where} ({len(trend.sources)} sources)."
    title = rep.title if len(rep.title) <= 140 else rep.title[:137] + "…"
    return f"Rising in {where}; e.g. “{title}” ({rep.source.removeprefix('rss_')})."


def summarize_one(trend: Trend, items: list[Evidence], llm: LLMClient | None) -> tuple[str, str]:
    """(summary, method) where method is 'llm' or 'fallback'."""
    if llm is not None and items:
        heads = "\n".join(f"- {e.title} ({e.source.removeprefix('rss_')})" for e in items[:8] if e.title)
        prompt = PROMPT.format(label=trend.label, where=", ".join(trend.categories) or "news", headlines=heads)
        try:
            text = _clean(llm.generate(prompt, system=SYSTEM))
            if len(text) >= 15:
                return text, "llm"
        except LLMError as e:
            log.warning("LLM summary failed for %s: %s", trend.label, e)
    return fallback_summary(trend, items), "fallback"


def summarize_trends(db: Database, trends: list[Trend], limit: int | None = None, force: bool = False,
                     llm: LLMClient | None | bool = True, now: datetime | None = None) -> dict[str, int]:
    """Fill trend.summary for up to `limit` trends (default llm.max_trends, 25); saves to the trends table."""
    from trending_agent.storage.db import get_state
    cfg = llm_settings()
    limit = limit or int(cfg.get("max_trends", 25))
    refresh = timedelta(hours=float(cfg.get("refresh_hours", 12)))
    now = now or datetime.now(UTC)
    if llm is True:
        client = get_llm()
        llm = client if client is not None and client.available() else None
    elif llm is False:
        llm = None
    state = get_state()
    counts = {"llm": 0, "fallback": 0, "cached": 0}
    for t in trends[:limit]:
        items = evidence(db, t, limit=8, now=now)
        sig = "|".join(sorted(e.id for e in items))[:2000]
        cached = state.get(STATE_KEY.format(tid=t.trend_id)) or {}
        fresh = cached.get("at") and now - datetime.fromisoformat(cached["at"]) < refresh
        if not force and cached.get("text") and (fresh or cached.get("sig") == sig) and \
                (cached.get("method") == "llm" or llm is None):
            t.summary = cached["text"]
            counts["cached"] += 1
        else:
            t.summary, method = summarize_one(t, items, llm)
            state.set(STATE_KEY.format(tid=t.trend_id), {"text": t.summary, "sig": sig, "at": now.isoformat(),
                                                         "method": method})
            counts[method] += 1
        db.execute("UPDATE trends SET summary = ? WHERE trend_id = ?", [t.summary, t.trend_id])
    if counts["llm"] or counts["fallback"]:
        log.info("summaries: %d by LLM, %d plain, %d cached", counts["llm"], counts["fallback"], counts["cached"])
    return counts
