"""
trending_agent/monitoring/validate.py

Ping sources: run each collector once WITHOUT storing anything, and report whether
it works, how many items it returned and how long it took. Used by
`trend validate` and scripts/validate_sources.py.

    from trending_agent.monitoring.validate import validate_sources
    rows = validate_sources(category="news")
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from trending_agent.core import registry
from trending_agent.core.config import (
    Settings,
    SourceConfig,
    get_settings,
    load_sources,
)
from trending_agent.core.progress import console, make_progress


@dataclass
class Check:
    source: str
    type: str
    category: str
    tier: str
    status: str            # ok | empty | error | skipped | disabled | no_collector
    items: int = 0
    seconds: float = 0.0
    sample: str = ""
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.status in ("ok", "skipped", "disabled")


def _check(cfg: SourceConfig, settings: Settings, client=None) -> Check:
    c = Check(cfg.id, cfg.type, str(cfg.category), cfg.tier, "ok")
    if not cfg.enabled:
        c.status, c.detail = "disabled", "enabled: false"
        return c
    if cfg.type not in registry.types():
        c.status, c.detail = "no_collector", f"no collector registered for type '{cfg.type}'"
        return c
    if cfg.missing_keys():
        c.status, c.detail = "skipped", f"needs {', '.join(cfg.missing_keys())}"
        return c
    t0 = time.perf_counter()
    collector = registry.build(cfg, settings=settings, client=client)
    try:
        if hasattr(collector, "validate"):           # streaming sources do a short sample
            result = collector.validate()
        else:
            result = collector.run()
    finally:
        collector.close()
    c.seconds = round(time.perf_counter() - t0, 1)
    c.items = result.count
    if result.status != "ok":
        c.status, c.detail = "error", result.error
    elif result.count == 0:
        c.status, c.detail = "empty", "responded but returned no items"
    else:
        c.sample = (result.signals[0].title or result.signals[0].text or result.signals[0].url)[:80]
    errors = getattr(collector, "feed_errors", None)
    if errors:
        names = sorted(errors) if isinstance(errors, dict) else sorted(str(e).split(":")[0] for e in errors)
        c.detail = (c.detail + "; " if c.detail else "") + f"{len(names)} feeds failed: " + \
            ", ".join(names[:8]) + (" ..." if len(names) > 8 else "")
    return c


def validate_sources(category: str | None = None, source_id: str | None = None, include_disabled: bool = False,
                     workers: int = 4, settings: Settings | None = None, sources: list[SourceConfig] | None = None,
                     client=None, show_progress: bool = True) -> list[Check]:
    settings = settings or get_settings()
    registry.autodiscover()
    if sources is None:
        sources = load_sources(category=category, source_id=source_id, enabled_only=not include_disabled)
    results: list[Check] = []
    progress = make_progress(transient=True) if show_progress else None
    task = progress.add_task("Checking sources", total=len(sources)) if progress else None
    if progress:
        progress.start()
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = {pool.submit(_check, cfg, settings, client): cfg for cfg in sources}
            for f in as_completed(futs):
                cfg = futs[f]
                try:
                    results.append(f.result())
                except Exception as e:  # noqa: BLE001 - logged and reported
                    results.append(Check(cfg.id, cfg.type, str(cfg.category), cfg.tier, "error",
                                         detail=f"{type(e).__name__}: {e}"))
                if progress:
                    progress.update(task, description=f"Checked {cfg.id}"[:28])
                    progress.advance(task)
    finally:
        if progress:
            progress.stop()
    order = {"error": 0, "no_collector": 1, "empty": 2, "ok": 3, "skipped": 4, "disabled": 5}
    return sorted(results, key=lambda c: (order.get(c.status, 9), c.category, c.source))


STYLE = {"ok": "green", "empty": "yellow", "error": "red", "no_collector": "red", "skipped": "dim", "disabled": "dim"}


def print_checks(checks) -> None:
    from rich.table import Table

    t = Table(title=f"Source check ({len(checks)})")
    for col, kw in (("Source", {"no_wrap": True}), ("Category", {}), ("Status", {"no_wrap": True}),
                    ("Items", {"justify": "right"}), ("Time", {"justify": "right"}),
                    ("Sample / detail", {"overflow": "fold"})):
        t.add_column(col, **kw)
    for c in checks:
        t.add_row(c.source, c.category, f"[{STYLE.get(c.status, 'white')}]{c.status}", str(c.items),
                  f"{c.seconds:.1f}s" if c.seconds else "", c.detail or c.sample)
    console.print(t)
    bad = [c for c in checks if not c.passed]
    console.print(f"[green]{sum(c.status == 'ok' for c in checks)} ok[/]  "
                  f"[yellow]{sum(c.status == 'empty' for c in checks)} empty[/]  "
                  f"[red]{len([c for c in bad if c.status != 'empty'])} failed[/]  "
                  f"[dim]{sum(c.status in ('skipped', 'disabled') for c in checks)} skipped/disabled[/]")
