"""
trending_agent/core/runner.py

One collection pass:
sources -> collectors -> raw store -> normalize -> language -> spam filter -> dedupe -> DB
        -> term extraction -> hourly + daily term counts (term_obs).
Used by `trend collect` now and by the scheduler in Week 3.

    from trending_agent.core.runner import run_collection
    summary = run_collection(category="news")          # or source_id="hackernews_top"
    print(summary.new_total)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC
from typing import TYPE_CHECKING

from trending_agent.collectors.base import CollectResult
from trending_agent.core import registry
from trending_agent.core.config import (
    Settings,
    SourceConfig,
    get_settings,
    load_sources,
)
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.progress import make_progress
from trending_agent.detection.timeseries import build_observations
from trending_agent.processing.dedupe import Deduper
from trending_agent.processing.geo import tag_regions
from trending_agent.processing.language import fill_languages
from trending_agent.processing.normalize import normalize
from trending_agent.processing.spam_filter import SpamFilter

if TYPE_CHECKING:
    import httpx

    from trending_agent.storage.db import Database
    from trending_agent.storage.raw_store import RawStore

log = get_logger(__name__)


@dataclass
class SourceSummary:
    source: str
    status: str
    fetched: int = 0
    new: int = 0
    dupes: int = 0
    spam: int = 0
    terms: int = 0
    elapsed: float = 0.0
    error: str = ""


@dataclass
class RunSummary:
    sources: list[SourceSummary] = field(default_factory=list)

    @property
    def new_total(self) -> int:
        return sum(s.new for s in self.sources)

    @property
    def terms_total(self) -> int:
        return sum(s.terms for s in self.sources)

    @property
    def fetched_total(self) -> int:
        return sum(s.fetched for s in self.sources)

    def count(self, status: str) -> int:
        return sum(1 for s in self.sources if s.status == status)

    @property
    def all_failed(self) -> bool:
        ran = [s for s in self.sources if s.status != "skipped"]
        return bool(ran) and all(s.status in ("error", "circuit_open") for s in ran)


def _run_one(cfg: SourceConfig, settings: Settings, client: httpx.Client | None) -> CollectResult:
    try:
        collector = registry.build(cfg, settings=settings, client=client)
    except Exception as e:  # noqa: BLE001 - unknown type, bad params
        from datetime import datetime
        return CollectResult(source=cfg.id, category=str(cfg.category), started_at=datetime.now(UTC),
                             status="error", error=f"{type(e).__name__}: {e}")
    try:
        return collector.run()
    finally:
        collector.close()


def run_collection(
    category: str | None = None,
    source_id: str | None = None,
    sources: list[SourceConfig] | None = None,
    settings: Settings | None = None,
    db: Database | None = None,
    raw: RawStore | None = None,
    client: httpx.Client | None = None,
    workers: int | None = None,
    show_progress: bool = True,
) -> RunSummary:
    settings = settings or get_settings()
    if db is None:
        from trending_agent.storage.db import get_db
        db = get_db()
    collect_cfg = getattr(settings, "collect", None) or {}
    if raw is None and collect_cfg.get("save_raw", True):
        from trending_agent.storage.raw_store import RawStore
        raw = RawStore(settings.paths.raw_dir)
    workers = max(1, int(workers or collect_cfg.get("workers", 4)))

    if sources is None:
        sources = load_sources(category=category, source_id=source_id)
    registry.autodiscover()

    extractor = None
    if collect_cfg.get("extract", True):
        from trending_agent.extraction.pipeline import TermExtractor
        extractor = TermExtractor()
    spam = SpamFilter()
    deduper = Deduper()
    preloaded = deduper.preload(db.recent_fingerprints(days=int(collect_cfg.get("dedupe_days", 3))))
    log.debug("dedupe preloaded %d fingerprints", preloaded)

    summary = RunSummary()
    if not sources:
        log.warning("no enabled sources matched")
        return summary

    progress = make_progress() if show_progress else None
    task = progress.add_task("Collecting", total=len(sources)) if progress else None
    if progress:
        progress.start()
    try:
        with ThreadPoolExecutor(max_workers=min(workers, len(sources))) as pool:
            futures = {pool.submit(_run_one, cfg, settings, client): cfg for cfg in sources}
            for fut in as_completed(futures):
                cfg = futures[fut]
                result = fut.result()
                summary.sources.append(_store(result, cfg, db, raw, deduper, spam, extractor))
                if progress:
                    progress.update(task, description=f"Collecting {cfg.id}")
                    progress.advance(task)
    finally:
        if progress:
            progress.stop()

    summary.sources.sort(key=lambda s: s.source)
    log.info("collect done: %d sources, %d fetched, %d new, %d term counts, %d errors",
             len(summary.sources), summary.fetched_total, summary.new_total, summary.terms_total,
             summary.count("error"))
    return summary


def _store(result: CollectResult, cfg: SourceConfig, db: Database, raw: RawStore | None,
           deduper: Deduper, spam: SpamFilter, extractor) -> SourceSummary:
    """Main thread only: ingest the signals, then record the run."""
    s = SourceSummary(source=result.source, status=result.status, fetched=result.count,
                      elapsed=result.elapsed, error=result.error)
    try:
        ingest(result.signals, cfg, db, raw, deduper, spam, extractor, s)
    except Exception as e:
        s.status, s.error = "error", f"storing failed: {type(e).__name__}: {e}"
        log.exception("storing %s failed", result.source)
    db.record_run(result, new_count=s.new)
    return s


def _options() -> dict:
    try:
        return dict(getattr(get_settings(), "collect", None) or {})
    except Exception:
        log.debug("collect options unreadable; using defaults", exc_info=True)
        return {}


def ingest(signals: list, cfg: SourceConfig, db: Database, raw: RawStore | None, deduper: Deduper,
           spam: SpamFilter, extractor, s: SourceSummary | None = None, count_scale: float = 1.0) -> SourceSummary:
    """raw save, clean, filter, dedupe, insert, extract terms. Fills in and returns the summary.

    Sources with `dedupe: id` in their config (Wikipedia daily top lists) are only de-duplicated by
    id: the same article on two different days is two observations, not a repeat.
    count_scale multiplies the stored term counts (backfill uses it for sampled history).
    """
    s = s or SourceSummary(source=cfg.id, status="ok", fetched=len(signals))
    if raw is not None and signals:
        refs = raw.write(cfg.id, [x.model_dump(mode="json") for x in signals])
        signals = [x.model_copy(update={"raw_ref": ref}) for x, ref in zip(signals, refs, strict=False)]
    cleaned = fill_languages(normalize(signals))
    empty = len(signals) - len(cleaned)
    opts = _options()
    if opts.get("geo", True):
        cleaned = tag_regions(cleaned)
    if opts.get("sentiment", False):
        from trending_agent.extraction.sentiment import add_sentiment
        cleaned = add_sentiment(cleaned)
    kept, s.spam = spam.filter(cleaned)
    unique, dropped = deduper.filter(kept, id_only=getattr(cfg, "dedupe", None) == "id")
    s.dupes = dropped + empty
    s.new = db.insert_signals(unique)
    if extractor is not None and unique:
        s.terms = _extract(unique, cfg, db, extractor, count_scale)
    return s


def _extract(signals: list, cfg: SourceConfig, db: Database, extractor, count_scale: float = 1.0) -> int:
    """Terms -> term table + hourly and daily counts. Returns term mentions counted."""
    sources = {x.source for x in signals}           # rss gives one source per outlet
    title_is_term = sources if getattr(cfg, "title_is_term", False) else set()
    weights = {src: cfg.weight for src in sources}
    terms = extractor.extract(signals, title_is_term=title_is_term, source_weights=weights)
    unique_terms = {t.term_id: (t.term_id, t.label, t.kind) for ts in terms for t in ts}
    db.upsert_terms(unique_terms.values())
    for size in ("1h", "1d"):
        obs = build_observations(signals, terms, size)
        if count_scale != 1.0:
            obs = [o.model_copy(update={"count": max(1, round(o.count * count_scale)),
                                        "weighted_count": round(o.weighted_count * count_scale, 3)}) for o in obs]
        db.upsert_term_obs(obs, bucket_size=size)
    return sum(len(ts) for ts in terms)
