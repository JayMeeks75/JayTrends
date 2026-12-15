"""
trending_agent/core/progress.py

Shared terminal progress bar. Every long-running command uses these helpers
so output looks the same everywhere.

    from trending_agent.core.progress import make_progress, track

    for src in track(sources, "Collecting"):
        ...

    with make_progress() as p:
        t = p.add_task("Backfill", total=30)
        p.update(t, description="Backfill wikipedia")
        p.advance(t)
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sized

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)


console = Console()


def make_progress(transient: bool = False) -> Progress:
    """Progress bar: spinner, label, bar, n/total, %, elapsed, ETA."""
    return Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.description:<28}"),
        BarColumn(bar_width=None),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=transient,
        expand=True,
    )


def track[T](items: Iterable[T], description: str = "Working", total: int | None = None) -> Iterator[T]:
    """Wrap any iterable with a progress bar."""
    if total is None and isinstance(items, Sized):
        total = len(items)
    with make_progress() as p:
        task = p.add_task(description, total=total)
        for item in items:
            yield item
            p.advance(task)
