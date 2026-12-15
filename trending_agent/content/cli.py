"""
trending_agent/content/cli.py

`trend content ...` commands (added to the main CLI in trending_agent/cli.py).

    trend content                          draft today's content (same as `trend content make`)
    trend content make --trend "NBA Cup" --format thread,blog --force
    trend content make --dry-run           which trends and formats would be drafted
    trend content list [--day D] [--status S]
    trend content show <id>
    trend content approve <id> [--force]   (re-reads your edits to the file first)
    trend content reject <id>
    trend content preview <id>             text exactly as each channel would get it
    trend content publish <id> [--channel bluesky]
    trend content metrics                  refresh likes / reposts for published posts
    trend content stats [--days 28]        what works, by format and angle
"""
from __future__ import annotations

from datetime import date

import typer
from rich.markdown import Markdown
from rich.table import Table

from trending_agent.core.progress import console

content_app = typer.Typer(help="Content drafts from today's trends: make, review, publish, measure.",
                          invoke_without_command=True, no_args_is_help=False)

STATUS_STYLE = {"draft": "cyan", "needs_fix": "yellow", "approved": "green", "published": "bold green",
                "rejected": "dim"}


def _db():
    from trending_agent.storage.db import get_db
    return get_db()


def _day(text: str | None) -> date | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise typer.BadParameter("use YYYY-MM-DD", param_hint="--day") from None


def _fail(e: Exception) -> None:
    console.print(f"[red]{e}[/]")
    raise typer.Exit(code=1)


@content_app.callback()
def _content(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        make(trend=None, fmt=None, top=None, force=False, no_llm=False, dry_run=False, day=None)


@content_app.command()
def make(
    trend: str | None = typer.Option(None, "--trend", "-t", help="One trend by id or name (skips the filters)"),
    fmt: str | None = typer.Option(None, "--format", "-f", help="Formats, e.g. thread,blog (default: by angle)"),
    top: int | None = typer.Option(None, "--top", "-n", min=1, max=50, help="Trends (default: max_per_day)"),
    force: bool = typer.Option(False, "--force", help="Redo drafts already made today"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Rules-based skeletons only (fast, no model)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be drafted; save nothing"),
    day: str | None = typer.Option(None, "--day", help="YYYY-MM-DD (default: today)"),
) -> None:
    """Draft content for today's best trends."""
    from trending_agent.content.config import FORMATS
    from trending_agent.content.pipeline import run_content
    formats = [f.strip() for f in fmt.split(",") if f.strip()] if fmt else None
    bad = [f for f in formats or [] if f not in FORMATS]
    if bad:
        raise typer.BadParameter(f"unknown format(s) {', '.join(bad)}; use {', '.join(FORMATS)}", param_hint="--format")
    db = _db()
    run = run_content(db, day=_day(day), top=top, formats=formats, trend_id=trend, force=force,
                      llm=not no_llm, dry_run=dry_run, progress=True)
    if dry_run:
        t = Table(title=f"Would draft · {run.day}")
        t.add_column("Trend")
        t.add_column("Formats")
        for label, fmts in run.planned:
            t.add_row(label, ", ".join(fmts))
        console.print(t if run.planned else "[yellow]No trend qualifies right now.[/]")
    else:
        _items_table(run.made + run.kept, f"Content · {run.day} · " + ("local LLM" if run.llm else "rules only"))
        if not run.llm and run.made and not no_llm:
            console.print("[yellow]No LLM reachable: drafts are short skeletons to edit. "
                          "Start Ollama for full drafts.[/]")
    if run.skipped:
        console.print("[dim]Skipped: " + "; ".join(f"{a} ({b})" for a, b in run.skipped[:8])
                      + (f" … +{len(run.skipped) - 8}" if len(run.skipped) > 8 else "") + "[/]")
    if run.made or run.kept:
        from trending_agent.content.store import content_dir
        console.print(f"Files: [bold]{content_dir(run.day)}[/]  ·  next: [bold]trend content approve <id>[/]")


def _items_table(items, title: str) -> None:
    if not items:
        console.print("[yellow]No drafts.[/] Trends need a growing outlook and score ≥ min_score "
                      "(config/content.yaml); try [bold]trend content make --dry-run[/].")
        return
    t = Table(title=title)
    for col in ("Id", "Trend", "Format", "Status", "By", "Checks"):
        t.add_column(col, overflow="fold")
    for it in items:
        probs = "; ".join(c["msg"] for c in it.errors) or ("; ".join(c["msg"] for c in it.checks) or "ok")
        t.add_row(it.id, it.label, it.format, f"[{STATUS_STYLE.get(it.status, '')}]{it.status}[/]", it.method,
                  probs[:120])
    console.print(t)


@content_app.command("list")
def list_cmd(
    day: str | None = typer.Option(None, "--day", help="YYYY-MM-DD (default: all recent)"),
    status: str | None = typer.Option(None, "--status", "-s", help="draft | needs_fix | approved | published"),
    limit: int = typer.Option(30, "--limit", "-n", min=1, max=500),
) -> None:
    """List drafts."""
    from trending_agent.content.store import list_items
    _items_table(list_items(_db(), day=_day(day), status=status, limit=limit), "Content drafts")


@content_app.command()
def show(item_id: str = typer.Argument(..., help="Draft id (see `trend content list`)")) -> None:
    """Show one draft, its checks and sources."""
    from trending_agent.content.store import get_item, sync_from_file
    db = _db()
    it = get_item(db, item_id)
    if it is None:
        _fail(ValueError(f"no content item {item_id!r}"))
    it = sync_from_file(db, it)
    console.print(f"[bold]{it.title}[/]  ·  {it.label} · {it.format} · "
                  f"[{STATUS_STYLE.get(it.status, '')}]{it.status}[/] · {it.method}")
    console.print(Markdown(it.body))
    for c in it.checks:
        console.print(f"[{'red' if c['level'] == 'error' else 'yellow'}]{c['level']}[/] {c['check']}: {c['msg']}")
    for h in it.pack.get("headlines", []):
        console.print(f"[dim][{h['n']}] {h['title']} — {h['url']}[/]")
    console.print(f"[dim]File: {it.path}[/]")


@content_app.command()
def approve(item_id: str = typer.Argument(...),
            force: bool = typer.Option(False, "--force", help="Approve even with failed checks")) -> None:
    """Approve a draft (reads edits from its file and re-checks them first)."""
    from trending_agent.content.store import ContentError, set_status
    try:
        it = set_status(_db(), item_id, "approved", force=force)
    except ContentError as e:
        _fail(e)
    console.print(f"[green]Approved[/] {it.id}. Publish with [bold]trend content publish {it.id}[/]")


@content_app.command()
def reject(item_id: str = typer.Argument(...)) -> None:
    """Reject a draft (it won't count as a repeat for later drafts)."""
    from trending_agent.content.store import ContentError, set_status
    try:
        it = set_status(_db(), item_id, "rejected")
    except ContentError as e:
        _fail(e)
    console.print(f"Rejected {it.id}.")


def _results(results, title: str) -> None:
    t = Table(title=title)
    for col in ("Channel", "Result", "Link / detail"):
        t.add_column(col, overflow="fold")
    style = {"posted": "green", "partial": "yellow", "error": "red", "skipped": "dim", "preview": "cyan"}
    for r in results:
        t.add_row(r.channel, f"[{style.get(r.status, '')}]{r.status}[/]", r.url or r.detail)
    console.print(t)


@content_app.command()
def preview(item_id: str = typer.Argument(...),
            channel: str | None = typer.Option(None, "--channel", "-c", help="One channel")) -> None:
    """Show exactly what each channel would receive (sends nothing)."""
    from trending_agent.content.publish import publish_item
    from trending_agent.content.store import ContentError
    try:
        results = publish_item(_db(), item_id, channels=[channel] if channel else None, dry_run=True)
    except ContentError as e:
        _fail(e)
    for r in results:
        console.rule(f"{r.channel} · {r.status}")
        for i, text in enumerate(r.texts, 1):
            console.print(f"[dim]{i}/{len(r.texts)} · {len(text)} chars[/]")
            console.print(text)


@content_app.command()
def publish(item_id: str = typer.Argument(...),
            channel: str | None = typer.Option(None, "--channel", "-c", help="Only this channel")) -> None:
    """Post an approved draft to its channels."""
    from trending_agent.content.publish import publish_item
    from trending_agent.content.store import ContentError
    try:
        results = publish_item(_db(), item_id, channels=[channel] if channel else None)
    except ContentError as e:
        _fail(e)
    _results(results, f"Publish · {item_id}")
    if not any(r.status in ("posted", "partial") for r in results):
        raise typer.Exit(code=1)


@content_app.command()
def metrics(days: int = typer.Option(14, "--days", "-d", min=1, max=365)) -> None:
    """Refresh likes / reposts / replies for posts published in the last N days."""
    from trending_agent.content.metrics import fetch_metrics
    n = fetch_metrics(_db(), days=days, progress=True)
    console.print(f"Engagement updated for {n} published item(s).")


@content_app.command()
def stats(days: int = typer.Option(28, "--days", "-d", min=1, max=365)) -> None:
    """Drafted / published / engagement by format and angle."""
    from trending_agent.content.metrics import MIN_SAMPLES, content_stats
    rows = content_stats(_db(), days)
    if not rows:
        console.print("[yellow]No content yet.[/] Run [bold]trend content[/].")
        return
    t = Table(title=f"Content · last {days} days (engagement = likes + 2 × reposts/replies/quotes)")
    for col in ("Angle", "Format", "Drafted", "Approved", "Published", "Rejected", "Measured", "Avg engagement"):
        t.add_column(col, justify="right" if col not in ("Angle", "Format") else "left")
    for r in rows:
        t.add_row(r.angle, r.format, str(r.drafted), str(r.approved), str(r.published), str(r.rejected),
                  str(r.measured), "—" if r.avg_engagement is None else f"{r.avg_engagement:.1f}")
    console.print(t)
    console.print(f"[dim]With prefer_performance on, formats with {MIN_SAMPLES}+ measured posts are ordered by "
                  "engagement for their angle.[/]")
