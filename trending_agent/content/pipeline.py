"""
trending_agent/content/pipeline.py

`trend content`: pick today's trends, build fact packs, draft each format, check, save.

    run = run_content(db)                          # today, settings from config/content.yaml
    run = run_content(db, trend_id="nba cup", formats=["thread"], force=True)
    for item in run.made: print(item.id, item.status)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from trending_agent.content.config import FORMATS, ContentConfig, load_content_config
from trending_agent.content.factpack import FactPack, build_factpack
from trending_agent.content.generate import make_draft
from trending_agent.content.guard import has_errors
from trending_agent.content.store import (
    ContentItem,
    content_dir,
    find_item,
    item_id,
    list_items,
    recent_for_trend,
    recent_hashes,
    save_item,
)
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)
SIMILAR_BITS = 6          # simhash distance at or below this = same piece as before


@dataclass
class ContentRun:
    day: date
    made: list[ContentItem] = field(default_factory=list)
    kept: list[ContentItem] = field(default_factory=list)          # already made today (not redone)
    skipped: list[tuple[str, str]] = field(default_factory=list)   # (trend, reason)
    planned: list[tuple[str, list[str]]] = field(default_factory=list)   # dry run: (trend, formats)
    llm: bool = False


def local_day(now: datetime | None = None) -> date:
    from trending_agent.core.config import get_settings
    now = now or datetime.now(UTC)
    return now.astimezone(ZoneInfo(get_settings().timezone)).date()


# -------------------------------------------------------------- selection --

def load_trends(db: Database, now: datetime, hours: int = 36, n: int = 100) -> list[Trend]:
    out = []
    for r in db.top_trends(n=n):
        try:
            t = Trend(**r)
        except (TypeError, ValueError):
            continue
        if t.last_seen >= now - timedelta(hours=hours):
            out.append(t)
    return out


def blocked_word(text: str, words: list[str]) -> str:
    low = (text or "").lower()
    for w in words:
        if w and re.search(rf"\b{re.escape(w.lower())}\b", low):
            return w
    return ""


def select_trends(db: Database, cfg: ContentConfig, day: date, now: datetime, top: int | None = None,
                  trend_id: str | None = None) -> tuple[list[Trend], list[tuple[str, str]]]:
    trends = load_trends(db, now)
    skipped: list[tuple[str, str]] = []
    if trend_id:
        key = trend_id.lower()
        hit = [t for t in trends if t.trend_id == key or t.label.lower() == key] or \
              [Trend(**r) for r in db.query("SELECT t.*, m.detector, m.provisional, m.forecast, m.signals FROM trends t "
                                             "LEFT JOIN trend_meta m USING (trend_id) WHERE t.trend_id = ? "
                                             "OR lower(t.label) = ?", [key, key])
               if _ok_row(r)]
        return hit[:1], ([] if hit else [(trend_id, "no such trend")])
    from trending_agent.detection.engine import _ignored_terms
    ignored = _ignored_terms()
    picked: list[Trend] = []
    limit = cfg.max_per_day if top is None else top
    for t in sorted(trends, key=lambda x: -x.score):
        fc = t.forecast or {}
        reason = ""
        if t.trend_id in ignored:
            reason = "on the blocklist (ignore_terms)"
        elif (t.signals or {}).get("runner_up"):
            reason = "runner-up, not a confirmed trend"
        elif t.score < cfg.min_score:
            reason = f"score {t.score:.0f} < {cfg.min_score:.0f}"
        elif cfg.outlooks and fc.get("outlook") not in cfg.outlooks:
            reason = f"outlook {fc.get('outlook') or 'unknown'} (want {', '.join(cfg.outlooks)})"
        elif t.provisional and not cfg.allow_provisional:
            reason = "day-one read (allow_provisional: false)"
        elif blocked_word(t.label, cfg.blocked_topics):
            reason = f"blocked topic: {blocked_word(t.label, cfg.blocked_topics)}"
        elif cfg.cooldown_days and recent_for_trend(db, t.trend_id, day, cfg.cooldown_days):
            reason = f"had content in the last {cfg.cooldown_days} days"
        if reason:
            skipped.append((t.label, reason))
            continue
        picked.append(t)
        if len(picked) >= limit:
            break
    return picked, skipped


def _ok_row(r: dict) -> bool:
    import json
    for k in ("terms", "sources", "categories", "regions", "evidence_urls", "forecast", "signals"):
        if isinstance(r.get(k), str):
            try:
                r[k] = json.loads(r[k])
            except ValueError:
                return False
    r["forecast"] = r.get("forecast") or {}
    r["signals"] = r.get("signals") or {}
    r["detector"] = r.get("detector") or "spike"
    r["provisional"] = bool(r.get("provisional"))
    return True


def choose_formats(db: Database, cfg: ContentConfig, pack: FactPack, formats: list[str] | None = None) -> list[str]:
    if formats:
        return [f for f in formats if f in FORMATS]
    out = cfg.formats_for(pack.angle)
    if cfg.prefer_performance:
        from trending_agent.content.metrics import performance
        perf = performance(db, angle=pack.angle)
        if perf:
            best = sorted(out, key=lambda f: -(perf.get(f, {}).get("score", -1)))
            out = best
    return out[: cfg.max_formats_per_trend]


# ----------------------------------------------------------------- running --

def _llm(llm):
    if llm is True:
        from trending_agent.intelligence.llm_client import get_llm
        client = get_llm()
        return client if client is not None and client.available() else None
    return llm or None


def run_content(db: Database, day: date | None = None, top: int | None = None, formats: list[str] | None = None,
                trend_id: str | None = None, force: bool = False, llm=True, dry_run: bool = False,
                progress: bool = False, now: datetime | None = None, cfg: ContentConfig | None = None) -> ContentRun:
    from trending_agent.processing.dedupe import hamming, simhash
    cfg = cfg or load_content_config()
    now = now or datetime.now(UTC)
    day = day or local_day(now)
    run = ContentRun(day=day)
    if not cfg.enabled and not trend_id:
        run.skipped.append(("all", "content is turned off (config/content.yaml enabled: false)"))
        return run
    trends, run.skipped = select_trends(db, cfg, day, now, top=top, trend_id=trend_id)
    client = None if dry_run else _llm(llm)
    run.llm = client is not None

    bar = task = None
    if progress and trends:
        from trending_agent.core.progress import make_progress
        bar = make_progress(transient=True)
        task = bar.add_task("Content", total=len(trends) * max(1, len(formats or []) or cfg.max_formats_per_trend))
        bar.start()
    try:
        for t in trends:
            pack = build_factpack(db, t, day, now)
            word = blocked_word(" ".join(h.title for h in pack.headlines), cfg.blocked_topics) if not trend_id else ""
            if word:
                run.skipped.append((t.label, f"blocked topic in headlines: {word}"))
                continue
            if not pack.headlines:
                run.skipped.append((t.label, "no headlines with links to cite"))
                continue
            fmts = choose_formats(db, cfg, pack, formats)
            if dry_run:
                run.planned.append((t.label, fmts))
                continue
            for fmt in fmts:
                if bar:
                    bar.update(task, description=f"{fmt} · {t.label[:18]}")
                old = find_item(db, day, t.trend_id, fmt)
                if old and not force:
                    run.kept.append(old)
                    if bar:
                        bar.advance(task)
                    continue
                if old and old.status == "published":
                    run.kept.append(old)
                    run.skipped.append((t.label, f"{fmt} already published"))
                    continue
                draft, problems = make_draft(pack, fmt, cfg, client)
                h = simhash(draft.body)
                for other, oh in recent_hashes(db, fmt, day - timedelta(days=30), exclude_id=old.id if old else ""):
                    if hamming(h, oh) <= SIMILAR_BITS:
                        problems.append({"level": "error", "check": "repeat", "msg": f"too similar to {other}"})
                        break
                pd = pack.to_dict()
                pd["_hashtags"] = draft.hashtags
                item = ContentItem(
                    id=old.id if old else item_id(day, t.label, fmt), day=day, trend_id=t.trend_id, label=t.label,
                    format=fmt, angle=pack.angle, status="needs_fix" if has_errors(problems) else "draft",
                    title=draft.title, body=draft.body, parts=draft.parts, pack=pd, checks=problems,
                    method=draft.method, model=draft.model, simhash=h, created_at=old.created_at if old else None)
                run.made.append(save_item(db, item))
                if bar:
                    bar.advance(task)
    finally:
        if bar:
            bar.stop()
    if run.made or run.kept:
        write_index(db, day)
        try:
            from trending_agent.content.report_hook import add_to_report
            add_to_report(db, day)
        except Exception:
            log.debug("could not add drafts to the report", exc_info=True)
    return run


ICON = {"draft": "📝", "needs_fix": "⚠️", "approved": "✅", "published": "📣", "rejected": "✖"}


def write_index(db: Database, day: date):
    items = list_items(db, day=day)
    folder = content_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Content drafts — {day:%A, %B %d, %Y}", "",
             "Edit any file, then `trend content approve <id>` and `trend content publish <id>`.", "",
             "| | Draft | Trend | Format | Status | Checks |", "|---|---|---|---|---|---|"]
    for it in items:
        probs = "; ".join(c["msg"] for c in it.errors) or ("ok" if not it.checks else
                                                           "; ".join(c["msg"] for c in it.checks))
        lines.append(f"| {ICON.get(it.status, '')} | [{it.title or it.id}]({it.id}.md) | {it.label} | {it.format} | "
                     f"{it.status} | {probs} |")
    path = folder / "index.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
