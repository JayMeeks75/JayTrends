"""
trending_agent/cli.py

CLI: collect | backfill | coldstart | detect | run | report | brief | dashboard | review | sources | serve |
     validate | stats | cleanup | export | alerts | version.

    trend --help
    trend collect                       # every enabled source
    trend collect -c news               # one category
    trend collect -s hackernews_top     # one source
    trend backfill --days 30            # load history so baselines exist (every source that keeps history)
    trend coldstart                     # day one: full backfill (incl. GDELT) + detect + report, one command
    trend brief                         # analyst briefing for today's top trends (LLM if running)
    trend dashboard                     # interactive dashboard in your browser (http://127.0.0.1:8000)
    trend review --sync                 # rewrite the auto section of docs/REVIEW_LOG.md; --gate prints the gate
    trend detect                        # score trends from the stored counts
    trend report                        # write data/reports/YYYY-MM-DD.md
    trend run                           # scheduler: collect + detect + report on schedule
    trend run --list                    # show the schedule only
    trend run --serve                   # scheduler + local API in one process
    trend serve                         # local API (http://127.0.0.1:8000/docs)
    trend validate                      # ping every source, store nothing
    trend stats | cleanup | backup | export | alerts --test
    trend sources                       # what's configured and ready
    trend sources --check               # last 7 days of run health
    python -m trending_agent --help

Commands not built yet print which build-plan week adds them.
"""
from __future__ import annotations

from datetime import date

import typer
from rich.table import Table

from trending_agent import __version__
from trending_agent.core.progress import console

app = typer.Typer(
    help="Uncle Jay Knows: find what's rising across free public sources.",
    no_args_is_help=True,
    add_completion=False,
)

STATUS_STYLE = {"ok": "green", "skipped": "dim", "error": "red", "circuit_open": "yellow"}


@app.callback()
def _main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logs"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Only warnings and errors"),
) -> None:
    from trending_agent.core.logging_setup import setup_logging
    setup_logging(level="DEBUG" if verbose else None, quiet=quiet)


def _config_error(e: Exception) -> None:
    console.print(f"[red]Config error:[/] {e}")
    raise typer.Exit(code=2)


@app.command()
def collect(
    source: str | None = typer.Option(None, "--source", "-s", help="Only this source id"),
    category: str | None = typer.Option(None, "--category", "-c", help="Only this category"),
    workers: int | None = typer.Option(None, "--workers", "-w", min=1, max=16, help="Sources at once"),
) -> None:
    """Run one collection pass over enabled sources."""
    from trending_agent.core.config import ConfigError
    from trending_agent.core.runner import run_collection

    try:
        summary = run_collection(category=category, source_id=source, workers=workers)
    except ConfigError as e:
        _config_error(e)
        return

    if not summary.sources:
        console.print("[yellow]No enabled sources matched.[/] Check config/sources/*.yaml")
        raise typer.Exit(code=1)

    table = Table(title="Collection", show_lines=False)
    for col, kw in (("Source", {"no_wrap": True}), ("Status", {"no_wrap": True}), ("Fetched", {"justify": "right"}),
                    ("New", {"justify": "right"}), ("Dupes", {"justify": "right"}),
                    ("Spam", {"justify": "right"}), ("Terms", {"justify": "right"}),
                    ("Time", {"justify": "right"}), ("Note", {"no_wrap": True, "overflow": "ellipsis", "max_width": 48})):
        table.add_column(col, **kw)
    for s in summary.sources:
        style = STATUS_STYLE.get(s.status, "white")
        table.add_row(s.source, f"[{style}]{s.status}", str(s.fetched), str(s.new), str(s.dupes),
                      str(s.spam), str(s.terms),
                      f"{s.elapsed:.1f}s", s.error.replace("missing keys: ", "needs ")[:90])
    console.print(table)
    console.print(
        f"[bold]{summary.new_total}[/] new signals from {summary.fetched_total} fetched, "
        f"{summary.terms_total} term mentions  |  "
        f"[green]{summary.count('ok')} ok[/]  [red]{summary.count('error')} error[/]  "
        f"[yellow]{summary.count('circuit_open')} paused[/]  [dim]{summary.count('skipped')} skipped[/]"
    )
    if summary.all_failed:
        raise typer.Exit(code=1)


@app.command()
def backfill(
    days: int = typer.Option(30, "--days", "-d", min=1, max=365, help="Days of history to load"),
    source: str | None = typer.Option(None, "--source", "-s", help="Only this source id"),
    gdelt: bool = typer.Option(False, "--gdelt", help="Also load sampled GDELT files (large downloads)"),
    gdelt_per_day: int = typer.Option(6, "--gdelt-per-day", min=1, max=96, help="GDELT files sampled per day"),
    all_: bool = typer.Option(False, "--all", "-a", help="Everything with history, GDELT included"),
    basic: bool = typer.Option(False, "--basic", help="Only Wikipedia + Hacker News (+ GDELT with --gdelt), as in v0.1"),
) -> None:
    """Load past days for every source that keeps history, so baselines exist on day 1."""
    summary = _backfill(days, source, gdelt or all_, gdelt_per_day, not basic)
    if summary is None:
        return
    if not summary.sources and not summary.skipped:
        console.print("[yellow]Nothing to backfill.[/] See `trend sources` for sources that keep history.")
        raise typer.Exit(code=1)
    _backfill_table(summary, days)
    if summary.sources and all(s.status == "error" for s in summary.sources):
        raise typer.Exit(code=1)


def _backfill(days: int, source: str | None, gdelt: bool, gdelt_per_day: int, extended: bool):
    from trending_agent.core.backfill import run_backfill
    from trending_agent.core.config import ConfigError
    try:
        return run_backfill(days=days, source_id=source, gdelt=gdelt, gdelt_per_day=gdelt_per_day, extended=extended)
    except ConfigError as e:
        _config_error(e)
        return None


def _backfill_table(summary, days: int) -> None:
    table = Table(title=f"Backfill ({days} days)")
    for col, kw in (("Source", {"no_wrap": True}), ("Status", {"no_wrap": True}), ("Fetched", {"justify": "right"}),
                    ("New", {"justify": "right"}), ("Terms", {"justify": "right"}),
                    ("Note", {"no_wrap": True, "overflow": "ellipsis", "max_width": 48})):
        table.add_column(col, **kw)
    for s in summary.sources:
        table.add_row(s.source, f"[{STATUS_STYLE.get(s.status, 'white')}]{s.status}", str(s.fetched), str(s.new),
                      str(s.terms), s.error)
    for line in summary.skipped:
        sid, _, why = line.partition(": ")
        table.add_row(sid, "[dim]skipped", "0", "0", "0", why)
    console.print(table)
    console.print(f"[bold]{summary.new_total}[/] new signals, {summary.terms_total} term counts, "
                  f"{summary.failures} failed requests")


@app.command()
def coldstart(
    days: int = typer.Option(30, "--days", "-d", min=7, max=120, help="Days of history to load"),
    gdelt_per_day: int = typer.Option(4, "--gdelt-per-day", min=1, max=96,
                                      help="GDELT files per day (each ~5-10 MB; 4 x 30 days is about 1 GB)"),
    no_gdelt: bool = typer.Option(False, "--no-gdelt", help="Skip GDELT (much faster, weaker news baseline)"),
    report_: bool = typer.Option(True, "--report/--no-report", help="Write today's report at the end"),
) -> None:
    """Day one in one command: backfill everything with history, then detect and write the report."""
    console.rule("[bold]1/3  Backfill")
    summary = _backfill(days, None, not no_gdelt, gdelt_per_day, True)
    if summary is None:
        return
    _backfill_table(summary, days)
    console.rule("[bold]2/3  Detect")
    from trending_agent.detection.engine import detect as run_detect
    from trending_agent.scoring.rank import save_trends
    from trending_agent.storage.db import get_db
    db = get_db()
    with console.status("Scoring terms..."):
        result = run_detect(db)
    if result.trends:
        save_trends(db, result.trends)
    console.print(f"{len(result.trends)} trends ({result.coldstart} on day-one baselines), "
                  f"{result.warming_up} terms still waiting for history, {result.history_days:.0f} days of data")
    if report_:
        console.rule("[bold]3/3  Report")
        from trending_agent.output.report_md import write_reports
        with console.status("Writing summaries, briefing and the report..."):
            paths, _ = write_reports(db)
        for p in paths:
            console.print(f"Written: [bold]{p}[/]")
    console.print("Next: [bold]trend dashboard[/] to explore, [bold]trend run --serve[/] to keep collecting.")


@app.command()
def detect(
    top: int = typer.Option(25, "--top", "-n", min=1, max=500, help="Trends to show"),
    min_score: float = typer.Option(0.0, "--min-score", help="Hide trends scoring below this"),
    stage: str | None = typer.Option(None, "--stage", help="emerging | rising | peaking | fading"),
    save: bool = typer.Option(True, "--save/--no-save", help="Store the results in the database"),
    summarize: bool = typer.Option(False, "--summarize", "-S", help="Write one-line summaries (LLM if running)"),
    alerts: bool = typer.Option(False, "--alerts", help="Send alerts for trends that qualify"),
) -> None:
    """Find and score current trends from the stored term counts."""
    from trending_agent.core.config import ConfigError, get_settings
    from trending_agent.detection.engine import detect as run_detect
    from trending_agent.scoring.rank import rank_trends, save_trends
    from trending_agent.scoring.score import load_scoring
    from trending_agent.storage.db import get_db

    try:
        settings, cfg = get_settings(), load_scoring()
    except ConfigError as e:
        _config_error(e)
        return
    db = get_db()
    if not db.scalar("SELECT count(*) FROM term_obs"):
        console.print("No term counts yet. Run [bold]trend collect[/] (and [bold]trend backfill[/]) first.")
        raise typer.Exit(code=1)
    with console.status("Scoring terms..."):
        result = run_detect(db, settings, cfg)
    if save and result.trends:
        save_trends(db, result.trends)
    shown = rank_trends(result.trends, n=top, min_score=min_score, stage=stage)
    if summarize and shown:
        from trending_agent.intelligence.summarize import summarize_trends
        with console.status("Writing summaries..."):
            done = summarize_trends(db, shown, limit=top)
        console.print(f"Summaries: {done['llm']} by LLM, {done['fallback']} plain, {done['cached']} cached")

    if shown:
        stages = {"rising": "green", "emerging": "cyan", "peaking": "yellow", "fading": "dim"}
        t = Table(title=f"Trends as of {result.as_of:%Y-%m-%d %H:%M} UTC")
        for col, kw in (("#", {"justify": "right"}), ("Trend", {"no_wrap": True, "overflow": "ellipsis", "max_width": 34}),
                        ("Score", {"justify": "right"}), ("Stage", {"no_wrap": True}),
                        ("Outlook", {"no_wrap": True}), ("z", {"justify": "right"}),
                        ("Cats", {"no_wrap": True, "overflow": "ellipsis", "max_width": 30}),
                        ("Top source", {"no_wrap": True, "overflow": "ellipsis", "max_width": 22})):
            t.add_column(col, **kw)
        for i, tr in enumerate(shown, 1):
            fc = tr.forecast or {}
            t.add_row(str(i), tr.label + (" [dim]◌[/]" if tr.provisional else ""), f"{tr.score:.0f}",
                      f"[{stages.get(tr.lifecycle_stage, 'white')}]{tr.lifecycle_stage}", fc.get("outlook", ""),
                      f"{tr.max_z:.1f}", ",".join(tr.categories), (tr.sources[0] if tr.sources else ""))
        console.print(t)
        if summarize:
            for i, tr in enumerate(shown, 1):
                if tr.summary:
                    console.print(f"[bold]{i}.[/] {tr.label}: [dim]{tr.summary}[/]")
        if alerts:
            from trending_agent.output.alerts import find_alerts, send_alerts
            found = find_alerts(db, result.trends)
            res = send_alerts(found) if found else {}
            console.print(f"Alerts: {len(found)} found" + (f", sent: {res}" if res else ""))
    else:
        console.print("[yellow]No trends right now.[/]")
    console.print(
        f"{len(result.trends)} trends  |  {result.scanned} terms scanned, {result.spikes} spikes, "
        f"{result.new_terms} new, {result.coldstart} day-one (◌), {result.unconfirmed} dropped (one category only), "
        f"{result.warming_up} waiting for history  |  {result.history_days:.1f} days of data")
    need = cfg.detection.min_history_buckets.get(cfg.detection.sizes[0], 7)
    if result.warming_up and result.history_days < need:
        console.print(f"[yellow]Terms need about {need} days of history before they can be judged.[/] "
                      "Run [bold]trend coldstart[/] (or [bold]trend backfill --all[/]) for history; until then "
                      "trends marked ◌ are judged on day-one baselines borrowed from comparable sources.")


@app.command()
def run(
    list_only: bool = typer.Option(False, "--list", "-l", help="Show the schedule and exit"),
    no_initial: bool = typer.Option(False, "--no-initial", help="Wait for each schedule instead of collecting now"),
    serve_api: bool = typer.Option(False, "--serve", help="Also run the local API (same process, no database lock)"),
    port: int = typer.Option(8000, "--port", min=1, max=65535, help="API port with --serve"),
) -> None:
    """Start the scheduler: collect, detect, summarize, alert and report on schedule (Ctrl+C to stop)."""
    from trending_agent.core.config import ConfigError, get_settings
    from trending_agent.core.scheduler import (
        ScheduleError,
        build_scheduler,
        last_successes,
    )
    from trending_agent.storage.db import get_db

    try:
        settings = get_settings()
        db = get_db()                          # take the database now; fails fast if another process has it
        sched, planned = build_scheduler(settings, run_on_start=False if no_initial else None,
                                         last_ok=last_successes(db))
    except (ConfigError, ScheduleError) as e:
        _config_error(e)
        return
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(settings.timezone)
    t = Table(title=f"Schedule ({settings.timezone})")
    for c in ("Job", "Schedule", "Next run"):
        t.add_column(c, no_wrap=True)
    t.add_column("Note", overflow="fold")
    for j in planned:
        nxt = j.next_run.astimezone(tz).strftime("%a %H:%M:%S") if j.next_run else "-"
        note = j.note.replace("skipped: ", "")
        t.add_row(f"[dim]{j.id}" if j.note else j.id, j.schedule, nxt, f"[dim]{note}")
    console.print(t)
    active = sum(1 for j in planned if not j.note)
    if list_only:
        return
    if not any(j.kind == "collect" and not j.note for j in planned):
        console.print("[red]No sources can run.[/] Check config/sources/*.yaml and keys in .env.")
        raise typer.Exit(code=1)
    console.print(f"[green]Running {active} jobs.[/] Logs: {settings.paths.logs_dir}  |  Ctrl+C to stop.")
    if serve_api:
        import os

        from trending_agent.output.api import serve_in_thread
        host = os.getenv("API_HOST") or "127.0.0.1"
        try:
            serve_in_thread(host, port, db)
            base = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
            console.print(f"Dashboard: {base}/dashboard   API: {base}/docs")
        except RuntimeError as e:
            console.print(f"[yellow]API not started:[/] {e}")
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        if sched.running:
            sched.shutdown(wait=False)
        console.print("Stopped.")


@app.command()
def report(
    day: str | None = typer.Option(None, "--date", help="YYYY-MM-DD (default: today). Past dates re-run detection as of that day"),
    html: bool = typer.Option(True, "--html/--no-html", help="Also write the HTML report"),
    top: int = typer.Option(25, "--top", "-n", min=1, max=200, help="Trends to include"),
    show: bool = typer.Option(False, "--show", help="Print the report in the terminal too"),
    open_: bool = typer.Option(False, "--open", help="Open the HTML report in your browser"),
) -> None:
    """Write the daily trend report: data/reports/YYYY-MM-DD.md and .html."""
    from trending_agent.core.config import ConfigError, get_settings
    from trending_agent.output.report_md import write_reports
    from trending_agent.storage.db import get_db

    when = None
    if day:
        try:
            when = date.fromisoformat(day)
        except ValueError:
            raise typer.BadParameter("use YYYY-MM-DD", param_hint="--date") from None
    try:
        settings = get_settings()
    except ConfigError as e:
        _config_error(e)
        return
    db = get_db()
    if not db.scalar("SELECT count(*) FROM term_obs"):
        console.print("No data yet. Run [bold]trend collect[/] (and [bold]trend backfill[/]) first.")
        raise typer.Exit(code=1)
    with console.status("Scoring trends, writing summaries and the report..."):
        paths, _ = write_reports(db, day=when, top=top, settings=settings, html=html)
    for p in paths:
        console.print(f"Report written: [bold]{p}[/]")
    if show:
        from rich.markdown import Markdown
        console.print(Markdown(paths[0].read_text(encoding="utf-8")))
    if open_ and len(paths) > 1:
        import webbrowser
        webbrowser.open(paths[1].resolve().as_uri())


@app.command()
def sources(
    check: bool = typer.Option(False, "--check", help="Show run health for the last 7 days"),
    all_: bool = typer.Option(False, "--all", "-a", help="Include disabled sources"),
) -> None:
    """List configured sources (or their health with --check)."""
    from trending_agent.core import registry
    from trending_agent.core.config import ConfigError, load_sources

    if check:
        from trending_agent.monitoring.source_health import source_health
        from trending_agent.storage.db import get_db
        rows = [h for h in source_health(get_db(), days=7) if all_ or h.enabled]
        if not any(h.runs for h in rows):
            console.print("No runs recorded yet. Run [bold]trend collect[/] first.")
            return
        state_style = {"ok": "green", "failing": "red", "stale": "yellow", "paused": "yellow", "skipped": "dim",
                       "never_run": "dim", "disabled": "dim"}
        t = Table(title="Source health (7 days)")
        for c, kw in (("Source", {"no_wrap": True}), ("State", {"no_wrap": True}), ("Last OK", {"no_wrap": True}),
                      ("Runs", {"justify": "right"}), ("Err %", {"justify": "right"}), ("New/run", {"justify": "right"}),
                      ("Avg s", {"justify": "right"}), ("Problem", {"overflow": "fold"})):
            t.add_column(c, **kw)
        order = {"failing": 0, "paused": 1, "stale": 2, "ok": 3, "never_run": 4, "skipped": 5, "disabled": 6}
        for h in sorted(rows, key=lambda h: (order.get(h.state, 9), h.source)):
            last_ok = h.last_ok.strftime("%m-%d %H:%M") if h.last_ok else "-"
            t.add_row(h.source, f"[{state_style.get(h.state, 'white')}]{h.state}", last_ok, str(h.runs),
                      f"{h.error_pct:.0f}", f"{h.avg_new:.0f}", f"{h.avg_seconds:.1f}", h.problem[:90])
        console.print(t)
        bad = [h for h in rows if h.state in ("failing", "stale", "paused")]
        console.print(f"{sum(h.state == 'ok' for h in rows)} ok  [red]{len(bad)} need attention[/]  "
                      f"[dim]{sum(h.state in ('skipped', 'never_run') for h in rows)} skipped/never run[/]")
        return

    try:
        cfgs = load_sources(enabled_only=not all_)
    except ConfigError as e:
        _config_error(e)
        return
    known = set(registry.types())
    t = Table(title=f"Sources ({len(cfgs)})")
    for c in ("Id", "Type", "Category", "Tier", "Schedule"):
        t.add_column(c, no_wrap=True)
    t.add_column("Status", overflow="fold")
    for c in sorted(cfgs, key=lambda x: (x.category, x.id)):
        if not c.enabled:
            status = "[dim]disabled"
        elif c.type not in known:
            status = "[red]no collector"
        elif c.missing_keys():
            status = f"[yellow]missing {', '.join(c.missing_keys())}"
        else:
            status = "[green]ready"
        t.add_row(c.id, c.type, str(c.category), c.tier, c.schedule or "-", status)
    console.print(t)


@app.command()
def serve(
    host: str = typer.Option(None, "--host", help="Default 127.0.0.1 (this PC only); API_HOST in .env"),
    port: int = typer.Option(None, "--port", min=1, max=65535, help="Default 8000; API_PORT in .env"),
) -> None:
    """Start the local read-only API (docs at /docs). Use `trend run --serve` while the scheduler runs."""
    import os

    from trending_agent.output.api import serve as run_api
    from trending_agent.storage.db import get_db

    host = host or os.getenv("API_HOST") or "127.0.0.1"
    port = port or int(os.getenv("API_PORT") or 8000)
    get_db()                                             # fail fast if `trend run` holds the database
    base = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
    console.print(f"API on {base}/docs · dashboard on {base}/dashboard  (Ctrl+C to stop)")
    try:
        run_api(host, port)
    except RuntimeError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(code=1) from None


@app.command()
def validate(
    source: str | None = typer.Option(None, "--source", "-s", help="Only this source id"),
    category: str | None = typer.Option(None, "--category", "-c", help="Only this category"),
    all_: bool = typer.Option(False, "--all", "-a", help="Include disabled sources (test before enabling)"),
    workers: int = typer.Option(4, "--workers", "-w", min=1, max=16),
) -> None:
    """Ping sources once without storing anything: does each one work right now?"""
    from trending_agent.core.config import ConfigError
    from trending_agent.monitoring.validate import print_checks, validate_sources
    try:
        checks = validate_sources(category=category, source_id=source, include_disabled=all_, workers=workers)
    except ConfigError as e:
        _config_error(e)
        return
    print_checks(checks)
    if any(c.status in ("error", "no_collector") for c in checks):
        raise typer.Exit(code=1)


@app.command()
def cleanup(
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Only show what would be deleted"),
) -> None:
    """Delete old raw files and rows (settings.yaml: raw_retention_days, retention)."""
    from trending_agent.monitoring.metrics import human_bytes
    from trending_agent.storage.db import get_db
    from trending_agent.storage.retention import run_retention
    with console.status("Checking old data..."):
        r = run_retention(get_db(), dry_run=dry_run)
    verb = "Would delete" if dry_run else "Deleted"
    console.print(f"{verb}: {r.raw_files} raw files ({human_bytes(r.raw_bytes)}), {r.signals:,} items, "
                  f"{r.hourly_rows:,} hourly counts, {r.runs:,} run records, {r.logs} old logs.")
    if not dry_run and r.total_rows:
        console.print("[dim]The database file reuses the freed space; it doesn't shrink on disk.[/]")


@app.command()
def backup(
    keep: int | None = typer.Option(None, "--keep", "-k", min=1, help="Backups to keep (default settings backup.keep)"),
    to: str | None = typer.Option(None, "--to", help="Folder (default settings backup.dir)"),
) -> None:
    """Zip the database and state store (safe; `trend run` also does this nightly)."""
    from trending_agent.storage.backup import run_backup
    from trending_agent.storage.db import get_db
    with console.status("Backing up..."):
        path = run_backup(get_db(), keep=keep, dest_dir=to)
    console.print(f"Backup: [bold]{path}[/] ({path.stat().st_size / 1e6:.1f} MB)")


@app.command()
def stats(days: int = typer.Option(7, "--days", "-d", min=1, max=365)) -> None:
    """Collection volume, errors and disk use."""
    from trending_agent.monitoring.metrics import collect_metrics, human_bytes
    from trending_agent.storage.db import get_db
    m = collect_metrics(get_db(), days=days)
    t = Table(title=f"Last {days} days")
    for c in ("Day", "Runs", "Errors", "Fetched", "New", "Minutes"):
        t.add_column(c, justify="right" if c != "Day" else "left")
    for d in m.daily:
        t.add_row(str(d["day"]), str(d["runs"]), str(d["errors"]), f"{d['fetched'] or 0:,}", f"{d['new'] or 0:,}",
                  f"{(d['seconds'] or 0) / 60:.1f}")
    console.print(t)
    if m.by_category:
        c = Table(title="New items by category")
        for col in ("Category", "Items", "Sources"):
            c.add_column(col, justify="right" if col != "Category" else "left")
        for r in m.by_category:
            c.add_row(r["category"], f"{r['signals']:,}", str(r["sources"]))
        console.print(c)
    st = m.storage
    console.print(f"Totals: {m.totals['new']:,} new items ({m.totals['new_per_day']:,}/day), {m.totals['error_pct']}% "
                  f"failed runs, {m.totals['terms']:,} terms, {m.totals['trends_tracked']} trends tracked")
    console.print(f"Disk: database {human_bytes(st['db_bytes'])}, raw {human_bytes(st['raw_bytes'])}, "
                  f"reports {human_bytes(st['reports_bytes'])}, logs {human_bytes(st['logs_bytes'])}")


@app.command()
def export(
    what: str = typer.Argument("trends", help="trends | history | series | signals | review"),
    fmt: str = typer.Option("csv", "--format", "-f", help="csv | json"),
    out: str | None = typer.Option(None, "--out", "-o", help="Output file (default data/exports/...)"),
    days: int = typer.Option(30, "--days", "-d", min=1, max=3650),
    term: str | None = typer.Option(None, "--term", "-t", help="Term for 'series'"),
    source: str | None = typer.Option(None, "--source", "-s", help="Source id for 'signals'"),
    top: int = typer.Option(100, "--top", "-n", min=1, max=10000),
    min_score: float = typer.Option(0.0, "--min-score"),
) -> None:
    """Export trends, score history, term series or items to CSV/JSON."""
    from trending_agent.output.export import KINDS
    from trending_agent.output.export import export as do_export
    from trending_agent.storage.db import get_db
    if what not in KINDS:
        raise typer.BadParameter(f"use one of {', '.join(KINDS)}", param_hint="WHAT")
    if fmt not in ("csv", "json"):
        raise typer.BadParameter("csv or json", param_hint="--format")
    path, n = do_export(get_db(), what, fmt, out, days, term, source, 25 if what == "review" and top == 100 else top,
                        min_score)
    console.print(f"{n:,} rows -> [bold]{path}[/]")


@app.command()
def alerts(
    test: bool = typer.Option(False, "--test", help="Send a test message to every configured channel"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Show what would be sent, send nothing"),
) -> None:
    """Check alert channels, or send alerts for current trends now."""
    from trending_agent.output.alerts import (
        channels,
        find_alerts,
        send_alerts,
        test_alert,
    )
    chans = channels()
    console.print("Channels: " + (", ".join(chans) if chans else "[yellow]none set up[/] (DISCORD_WEBHOOK_URL, "
                                  "SLACK_WEBHOOK_URL, NTFY_TOPIC or SMTP_* in .env)"))
    if test:
        if not chans:
            raise typer.Exit(code=1)
        res = send_alerts([test_alert()], mark=False)
        for ch, r in res.items():
            console.print(f"  {ch}: {'[green]' if r == 'ok' else '[red]'}{r}")
        raise typer.Exit(code=0 if all(r == "ok" for r in res.values()) else 1)
    from trending_agent.core.models import Trend
    from trending_agent.storage.db import get_db
    db = get_db()
    rows = db.top_trends(n=50)
    trends = [Trend(**r) for r in rows]
    found = find_alerts(db, trends)
    if not found:
        console.print("Nothing to alert right now.")
        return
    for a in found:
        console.print(f"[bold]{a.title}[/]")
        console.print(f"  {a.body}")
    if not dry_run:
        res = send_alerts(found)
        console.print(f"Sent: {res or 'no channels'}")


@app.command()
def brief(
    top: int = typer.Option(10, "--top", "-n", min=1, max=50, help="Trends covered"),
    force: bool = typer.Option(False, "--force", help="Rewrite notes even if cached for today"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Rules only (fast, no model)"),
    detect_: bool = typer.Option(True, "--detect/--saved", help="Re-run detection first, or use saved trends"),
) -> None:
    """Analyst briefing: what / why now / angle / watch next for today's top trends."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    from trending_agent.core.config import get_settings
    from trending_agent.core.models import Trend
    from trending_agent.intelligence.briefing import build_briefing
    from trending_agent.storage.db import get_db
    settings = get_settings()
    db = get_db()
    if detect_:
        from trending_agent.detection.engine import detect as run_detect
        from trending_agent.scoring.rank import save_trends
        with console.status("Scoring terms..."):
            result = run_detect(db)
        if result.trends:
            save_trends(db, result.trends)
        trends = result.trends[:top]
    else:
        trends = [Trend(**r) for r in db.top_trends(n=top)]
    if not trends:
        console.print("[yellow]No trends to brief on.[/] Run [bold]trend coldstart[/] or keep collecting.")
        raise typer.Exit(code=1)
    day = _dt.now(ZoneInfo(settings.timezone)).date()
    b = build_briefing(db, trends, day=day, limit=top, llm=not no_llm, force=force, progress=True)
    path = settings.paths.reports_dir / f"{day:%Y-%m-%d}.brief.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(b.markdown(), encoding="utf-8")
    from rich.markdown import Markdown
    console.print(Markdown(b.markdown()))
    console.print(f"[dim]{b.counts['llm']} by LLM, {b.counts['fallback']} by rules, {b.counts['cached']} cached · "
                  f"written to {path}[/]")


@app.command()
def dashboard(
    host: str = typer.Option(None, "--host", help="Default 127.0.0.1; API_HOST in .env"),
    port: int = typer.Option(None, "--port", min=1, max=65535, help="Default 8000; API_PORT in .env"),
    no_open: bool = typer.Option(False, "--no-open", help="Don't open the browser"),
) -> None:
    """Interactive dashboard: trends, forecasts, analyst notes, review buttons, decision gate."""
    import os
    import threading
    import webbrowser

    from trending_agent.output.api import serve as run_api
    from trending_agent.storage.db import get_db
    host = host or os.getenv("API_HOST") or "127.0.0.1"
    port = port or int(os.getenv("API_PORT") or 8000)
    get_db()
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}/dashboard"
    console.print(f"Dashboard on [bold]{url}[/]  (Ctrl+C to stop)")
    if not no_open:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        run_api(host, port)
    except RuntimeError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(code=1) from None


@app.command()
def review(
    sync: bool = typer.Option(True, "--sync/--no-sync", help="Rewrite the auto section of docs/REVIEW_LOG.md"),
    gate: bool = typer.Option(True, "--gate/--no-gate", help="Print the decision-gate numbers"),
) -> None:
    """Decision gate from your dashboard reviews; keeps docs/REVIEW_LOG.md in step."""
    from trending_agent.output.review import decision_gate, sync_review_log
    from trending_agent.storage.db import get_db
    db = get_db()
    if sync:
        console.print(f"Review log updated: [bold]{sync_review_log(db)}[/]")
    if gate:
        g = decision_gate(db)
        mark = {True: "[green]pass[/]", False: "[red]not yet[/]", None: "[dim]not enough reviews[/]"}
        t = Table(title=f"Decision gate · {g.days_reviewed} days reviewed, {g.reviewed} trends judged")
        for col in ("Question", "Pass mark", "Result", ""):
            t.add_column(col)
        t.add_row("Real share of top trends (14 d)", "≥ 70%", "—" if g.precision is None else f"{g.precision:.0%}",
                  mark[g.passes.get("precision")])
        t.add_row("Avg lead on unseen real trends", "≥ 3 days", "—" if g.lead_days is None else f"{g.lead_days} d",
                  mark[g.passes.get("lead_days")])
        t.add_row("Real trends still growing at 2 wk", "≥ 40%",
                  "—" if g.still_growing is None else f"{g.still_growing:.0%}", mark[g.passes.get("still_growing")])
        t.add_row("Trends acted on", "some", str(g.acted), mark[g.passes.get("acted")])
        console.print(t)


from trending_agent.content.cli import content_app

app.add_typer(content_app, name="content")


@app.command()
def version() -> None:
    """Show the installed version."""
    console.print(f"trending-agent {__version__}")


def _forward_to_server(args: list[str]) -> bool:
    """The database is held by `trend run --serve`: run this command inside that process instead.
    Returns False (nothing printed) when there's no server to forward to."""
    import os
    import sys

    import httpx

    from trending_agent.output.api import _CLI_BLOCKED, cli_token_path
    if os.getenv("TREND_FORWARDED") or not args or args[0] in _CLI_BLOCKED:
        return False
    try:
        token = cli_token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return False
    host = os.getenv("API_HOST") or "127.0.0.1"
    base = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{os.getenv('API_PORT') or 8000}"
    try:
        r = httpx.post(f"{base}/api/cli", json={"args": args}, headers={"X-Trend-Token": token}, timeout=3600)
    except httpx.HTTPError:
        return False
    if r.status_code != 200:
        return False
    data = r.json()
    sys.stdout.write(data.get("output", ""))
    console.print("[dim](ran inside the running server, which has the database)[/]")
    raise SystemExit(int(data.get("exit_code") or 0))


def main() -> None:
    """Entry point: the app, with friendly messages for errors every command can hit."""
    import sys

    from trending_agent.storage.db import DatabaseLocked
    try:
        app()
    except DatabaseLocked as e:
        if _forward_to_server(sys.argv[1:]):
            return
        console.print(f"[red]Database busy:[/] {e}")
        console.print("Start it with [bold]trend run --serve[/] and commands like [bold]trend report[/] "
                      "will run inside it without stopping it.")
        raise SystemExit(3) from None


if __name__ == "__main__":
    main()
