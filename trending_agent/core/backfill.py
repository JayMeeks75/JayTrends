"""
trending_agent/core/backfill.py

Load past days of data so baselines exist on day one.

    from trending_agent.core.backfill import run_backfill
    summary = run_backfill(days=30)

Sources (only those enabled in config/sources/*.yaml):
  wikipedia   top articles per day, same projects and top_n as the live source
  hackernews  every story per day (Algolia search)             - matches what the live collector sees
  gdelt       sampled 15-minute files, counts scaled up        - OFF unless gdelt=True (large downloads)
  any collector with history(day):                             - v0.2
      academic   arXiv (submitted that day), OpenAlex, PubMed, bioRxiv/medRxiv
      gov        Federal Register (published that day), openFDA recalls (reported that day)
      json_api   sources with a params.backfill block (Guardian is set up; add your own)

Not backfilled: RSS feeds (feeds keep no history), Reddit, GitHub (no useful history for term baselines).
Those sources build their own baseline as they run. Until then detection judges them on day one
with borrowed baselines (detection/coldstart.py) and marks those trends provisional.

Safe to run twice: items already stored are skipped, so counts are never doubled.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from trending_agent.core import registry
from trending_agent.core.config import (
    Settings,
    SourceConfig,
    get_settings,
    load_sources,
)
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Signal
from trending_agent.core.progress import make_progress
from trending_agent.core.runner import SourceSummary, ingest
from trending_agent.processing.dedupe import Deduper
from trending_agent.processing.spam_filter import SpamFilter

if TYPE_CHECKING:
    import httpx

    from trending_agent.collectors.base import BaseCollector
    from trending_agent.storage.db import Database

log = get_logger(__name__)

HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
GDELT_FILES = "http://data.gdeltproject.org/gdeltv2/{stamp}.gkg.csv.zip"
SUPPORTED = ("wikipedia", "hackernews", "gdelt")
MAX_FAILURES_IN_A_ROW = 5


@dataclass
class Step:
    label: str
    fetch: Callable[[], list[Signal]]
    scale: float = 1.0


@dataclass
class BackfillSummary:
    sources: list[SourceSummary] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)       # "id: reason"
    failures: int = 0

    @property
    def new_total(self) -> int:
        return sum(s.new for s in self.sources)

    @property
    def terms_total(self) -> int:
        return sum(s.terms for s in self.sources)


# ------------------------------------------------------------------ helpers --

def runs_per_day(schedule: str | None, default: int = 96) -> int:
    """'every 15m' -> 96, 'every 1h' -> 24, 'daily 06:30' -> 1."""
    if not schedule:
        return default
    s = schedule.strip().lower()
    if s.startswith("daily"):
        return 1
    m = re.match(r"every\s+(\d+)\s*(m|min|minutes?|h|hours?)", s)
    if not m:
        return default
    n = int(m.group(1))
    per_hour = 60 / n if m.group(2).startswith("m") else 1 / n
    return max(1, round(per_hour * 24))


def _stamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _at(sig: Signal, when: datetime | None = None) -> Signal:
    """Make the signal count in the bucket of its own time, not today's."""
    t = sig.published_at or when
    return sig.model_copy(update={"fetched_at": t}) if t else sig


def _days(days: int) -> list[date]:
    today = datetime.now(UTC).date()
    return [today - timedelta(days=d) for d in range(days, 0, -1)]      # oldest first, ends yesterday


# -------------------------------------------------------------------- plans --

def _plan_wikipedia(c: BaseCollector, days: int, **_) -> list[Step]:
    projects = c.params.get("projects", ["en.wikipedia"])
    top_n = int(c.params.get("top_n", 200))
    pause = float(c.params.get("backfill_delay", 0.3))     # Wikimedia answers bursts with 429 + a long wait
    steps = []
    for day in _days(days):
        for project in projects:
            def fetch(project=project, day=day) -> list[Signal]:
                time.sleep(pause)
                articles = c.top_on(project, day)[:top_n]
                return [_at(s) for s in c._signals(project, day, articles)]
            steps.append(Step(f"wikipedia {project} {day}", fetch))
    return steps


def _plan_hackernews(c: BaseCollector, days: int, **_) -> list[Step]:
    def make(day: date) -> Step:
        def fetch() -> list[Signal]:
            a = int(_stamp(day).timestamp())
            data = c.get_json(HN_SEARCH, params={
                "tags": "story", "hitsPerPage": 1000,
                "numericFilters": f"created_at_i>={a},created_at_i<{a + 86400}"})
            out = []
            for h in data.get("hits", []):
                title = h.get("title") or ""
                if not title or not h.get("created_at_i"):
                    continue
                ts = datetime.fromtimestamp(h["created_at_i"], tz=UTC)
                out.append(c.signal(
                    native_id=str(h["objectID"]),
                    url=h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                    title=title, text=h.get("story_text") or "", published_at=ts, fetched_at=ts, lang="en",
                    metrics={"score": h.get("points") or 0, "comments": h.get("num_comments") or 0}))
            return out
        return Step(f"hackernews {day}", fetch)
    return [make(d) for d in _days(days)]


def _plan_gdelt(c: BaseCollector, days: int, gdelt_per_day: int = 6, **_) -> list[Step]:
    per_day = max(1, min(int(gdelt_per_day), 96))
    live = runs_per_day(c.cfg.schedule)
    scale = max(live / per_day, 1.0)                 # sampled files stand in for all the live runs
    gap = 24 // per_day if per_day <= 24 else 0
    steps = []
    for day in _days(days):
        for i in range(per_day):
            when = _stamp(day) + (timedelta(hours=i * gap) if gap else timedelta(minutes=15 * i))

            def fetch(when=when) -> list[Signal]:
                import httpx as _httpx
                try:
                    data = c.get(GDELT_FILES.format(stamp=when.strftime("%Y%m%d%H%M%S")), timeout=120).content
                except _httpx.HTTPStatusError as e:
                    if e.response.status_code == 404:
                        return []
                    raise
                return [_at(s, when) for s in c.parse_gkg(data)]
            steps.append(Step(f"gdelt {when:%Y-%m-%d %H:%M}", fetch, scale))
    return steps


def _plan_history(c: BaseCollector, days: int, **_) -> list[Step]:
    """Generic plan for collectors that implement history(day)."""
    def make(day: date) -> Step:
        def fetch() -> list[Signal]:
            noon = _stamp(day) + timedelta(hours=12)
            return [_at(s, noon) for s in c.history(day)]
        return Step(f"{c.id} {day}", fetch)
    return [make(d) for d in _days(days)]


PLANS = {"wikipedia": _plan_wikipedia, "hackernews": _plan_hackernews, "gdelt": _plan_gdelt}


def history_sources(sources: list[SourceConfig], settings: Settings | None = None) -> list[str]:
    """Ids of enabled sources that `trend backfill` can load (for `trend sources` / docs)."""
    registry.autodiscover()
    out = []
    for cfg in sources:
        if not cfg.enabled:
            continue
        if cfg.type in SUPPORTED:
            out.append(cfg.id)
            continue
        try:
            c = registry.build(cfg, settings=settings)
        except Exception:
            log.debug("backfill: could not build %s", cfg.id, exc_info=True)
            continue
        try:
            if c.supports_history():
                out.append(cfg.id)
        finally:
            c.close()
    return out


# ---------------------------------------------------------------------- run --

def run_backfill(
    days: int = 30,
    source_id: str | None = None,
    gdelt: bool = False,
    gdelt_per_day: int = 6,
    extended: bool = True,
    settings: Settings | None = None,
    db: Database | None = None,
    client: httpx.Client | None = None,
    sources: list[SourceConfig] | None = None,
    show_progress: bool = True,
) -> BackfillSummary:
    settings = settings or get_settings()
    if db is None:
        from trending_agent.storage.db import get_db
        db = get_db()
    registry.autodiscover()
    if sources is None:
        sources = load_sources(source_id=source_id)
    summary = BackfillSummary()

    plans: list[tuple[SourceConfig, BaseCollector, list[Step]]] = []
    for cfg in sources:
        if cfg.type not in SUPPORTED:
            if not extended and not source_id:
                continue
            if cfg.missing_keys():
                if source_id:
                    summary.skipped.append(f"{cfg.id}: needs {', '.join(cfg.missing_keys())}")
                continue
            collector = registry.build(cfg, settings=settings, client=client)
            if not collector.supports_history():
                collector.close()
                if source_id:
                    summary.skipped.append(f"{cfg.id}: no history to load for type '{cfg.type}'")
                continue
            plans.append((cfg, collector, _plan_history(collector, days)))
            continue
        if cfg.type == "gdelt" and not gdelt and not source_id:
            summary.skipped.append(f"{cfg.id}: large downloads, add --gdelt to include")
            continue
        if cfg.type == "gdelt" and cfg.params.get("mode", "gkg") != "gkg":
            summary.skipped.append(f"{cfg.id}: only gkg mode can be backfilled")
            continue
        if cfg.missing_keys():
            summary.skipped.append(f"{cfg.id}: needs {', '.join(cfg.missing_keys())}")
            continue
        collector = registry.build(cfg, settings=settings, client=client)
        plans.append((cfg, collector, PLANS[cfg.type](collector, days, gdelt_per_day=gdelt_per_day)))

    from trending_agent.extraction.pipeline import TermExtractor
    extractor = TermExtractor()
    spam = SpamFilter()
    total = sum(len(steps) for _, _, steps in plans)
    progress = make_progress() if show_progress else None
    task = progress.add_task("Backfill", total=total) if progress else None
    if progress:
        progress.start()
    try:
        for cfg, collector, steps in plans:
            s = SourceSummary(source=cfg.id, status="ok")
            deduper = Deduper()
            deduper.preload([(r["id"], r["canonical_url"], r["simhash"]) for r in
                             db.query("SELECT id, canonical_url, simhash FROM signals WHERE source = ?", [cfg.id])])
            in_a_row = 0
            try:
                for step in steps:
                    if progress:
                        progress.update(task, description=step.label[:28])
                    try:
                        signals = step.fetch()
                        in_a_row = 0
                    except Exception as e:  # noqa: BLE001 - one bad day must not stop the rest
                        summary.failures += 1
                        in_a_row += 1
                        s.error = f"{type(e).__name__}: {e}"[:120]
                        log.debug("backfill step %s failed: %s", step.label, e)
                        if progress:
                            progress.advance(task)
                        if in_a_row >= MAX_FAILURES_IN_A_ROW:
                            s.status = "error"
                            log.warning("%s: %d failures in a row, giving up on this source (%s)",
                                        cfg.id, in_a_row, s.error)
                            if progress:
                                progress.advance(task, len(steps) - steps.index(step) - 1)
                            break
                        continue
                    s.fetched += len(signals)
                    if signals:
                        part = ingest(signals, cfg, db, None, deduper, spam, extractor, count_scale=step.scale)
                        s.new, s.dupes, s.spam, s.terms = (s.new + part.new, s.dupes + part.dupes,
                                                           s.spam + part.spam, s.terms + part.terms)
                    if progress:
                        progress.advance(task)
            finally:
                collector.close()
            if s.status == "ok" and s.fetched == 0 and s.error:
                s.status = "error"
            summary.sources.append(s)
    finally:
        if progress:
            progress.stop()
    log.info("backfill done: %d new signals, %d term counts, %d failed requests",
             summary.new_total, summary.terms_total, summary.failures)
    return summary
