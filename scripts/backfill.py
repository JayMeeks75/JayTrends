"""
scripts/backfill.py

Load history so baselines exist on day 1 (same as `trend backfill`).

    python scripts/backfill.py                  # 20 days: every enabled source that keeps history
    python scripts/backfill.py --basic          # only Wikipedia + Hacker News (v0.1 behaviour)
    python scripts/backfill.py --days 14
    python scripts/backfill.py --source hackernews_top
    python scripts/backfill.py --gdelt          # also sampled GDELT files (large downloads)

Shows a progress bar. Safe to run twice: items already stored are skipped.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from trending_agent.core.backfill import run_backfill
from trending_agent.core.logging_setup import setup_logging
from trending_agent.core.progress import console


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", "-d", type=int, default=20, help="days of history (default 20)")
    ap.add_argument("--source", "-s", help="only this source id")
    ap.add_argument("--basic", action="store_true", help="only Wikipedia + Hacker News (+ GDELT with --gdelt)")
    ap.add_argument("--gdelt", action="store_true", help="include GDELT (sampled files, big downloads)")
    ap.add_argument("--gdelt-per-day", type=int, default=6, help="GDELT files sampled per day (default 6)")
    args = ap.parse_args(argv)
    if not 1 <= args.days <= 365:
        ap.error("--days must be between 1 and 365")

    setup_logging(quiet=True)
    summary = run_backfill(days=args.days, source_id=args.source, gdelt=args.gdelt,
                           gdelt_per_day=args.gdelt_per_day, extended=not args.basic)
    for s in summary.sources:
        console.print(f"{s.source:<18} {s.status:<6} fetched {s.fetched:>7}  new {s.new:>7}  "
                      f"terms {s.terms:>8}  {s.error}")
    for line in summary.skipped:
        console.print(f"[dim]skipped {line}[/]")
    console.print(f"[bold]{summary.new_total}[/] new signals, {summary.terms_total} term counts, "
                  f"{summary.failures} failed requests")
    return 1 if summary.sources and all(s.status == "error" for s in summary.sources) else 0


if __name__ == "__main__":
    raise SystemExit(main())
