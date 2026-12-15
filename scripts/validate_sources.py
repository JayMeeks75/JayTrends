"""
scripts/validate_sources.py

Ping every enabled source once and report status. Nothing is stored. Same as `trend validate`.

    python scripts/validate_sources.py               # every enabled source
    python scripts/validate_sources.py --all         # include disabled ones (to test before enabling)
    python scripts/validate_sources.py -c news
    python scripts/validate_sources.py -s google_trends

Exit code 1 if any source errors (useful in scripts/CI).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from trending_agent.core.logging_setup import setup_logging
from trending_agent.monitoring.validate import print_checks, validate_sources


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-s", "--source", help="only this source id")
    ap.add_argument("-c", "--category", help="only this category")
    ap.add_argument("-a", "--all", action="store_true", help="include disabled sources")
    ap.add_argument("-w", "--workers", type=int, default=4, help="sources checked at the same time")
    args = ap.parse_args(argv)
    setup_logging(quiet=True)
    checks = validate_sources(category=args.category, source_id=args.source, include_disabled=args.all,
                              workers=args.workers)
    print_checks(checks)
    return 1 if any(c.status in ("error", "no_collector") and c.status != "disabled" for c in checks) else 0


if __name__ == "__main__":
    raise SystemExit(main())
