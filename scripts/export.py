"""
scripts/export.py

Export trends to CSV/JSON (same as `trend export`). Files go to data/exports/ unless --out is given.

    python scripts/export.py trends                       # current trends, CSV
    python scripts/export.py trends --format json --min-score 50
    python scripts/export.py history --days 60            # score snapshots over time
    python scripts/export.py series --term nvidia         # daily counts per source for one term
    python scripts/export.py series --top 10              # ... for the top 10 trends
    python scripts/export.py signals --source google_trends --days 7
    python scripts/export.py review                       # blank review sheet for today's top 25
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from trending_agent.core.logging_setup import setup_logging
from trending_agent.core.progress import console
from trending_agent.output.export import KINDS, export
from trending_agent.storage.db import get_db


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=KINDS, help="what to export")
    ap.add_argument("-f", "--format", choices=["csv", "json"], default="csv")
    ap.add_argument("-o", "--out", help="output file (default data/exports/<what>-<date>.<format>)")
    ap.add_argument("-d", "--days", type=int, default=30, help="how far back (default 30)")
    ap.add_argument("-t", "--term", help="term for 'series'")
    ap.add_argument("-s", "--source", help="source id for 'signals'")
    ap.add_argument("-n", "--top", type=int, default=100, help="max trends (trends/series/review)")
    ap.add_argument("--min-score", type=float, default=0.0)
    args = ap.parse_args(argv)
    setup_logging(quiet=True)
    db = get_db()
    with console.status(f"Exporting {args.what}..."):
        path, n = export(db, args.what, args.format, args.out, args.days, args.term, args.source,
                         25 if args.what == "review" and args.top == 100 else args.top, args.min_score)
    console.print(f"{n} rows -> [bold]{path}[/]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
