"""
scripts/clean_gkg_boilerplate.py

One-off cleanup (v0.2.1). Before 0.2.1 the GDELT GKG collector counted the share-button
"organizations" GDELT lists on almost every article (Twitter, Facebook, Instagram ...), which
pushed "X (Twitter)" into the top trends. New collections skip them; this removes the counts
already stored for GKG sources so they stop affecting detection now.

    python scripts/clean_gkg_boilerplate.py            # show what would be deleted
    python scripts/clean_gkg_boilerplate.py --apply    # delete (stop `trend run` first)

Only term counts from GKG sources are touched. The same terms from other sources (Bluesky,
news feeds ...) are kept.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

from trending_agent.collectors.gdelt import DEFAULT_GKG_IGNORE
from trending_agent.core.config import load_sources
from trending_agent.core.logging_setup import setup_logging
from trending_agent.core.progress import console
from trending_agent.extraction.canonicalize import Canonicalizer
from trending_agent.storage.db import get_db


def gkg_sources() -> list[str]:
    return [c.id for c in load_sources(enabled_only=False)
            if c.type == "gdelt" and (c.params or {}).get("mode", "gkg") == "gkg"]


def boilerplate_terms(source_ids: list[str]) -> set[str]:
    canon = Canonicalizer()
    names: set[str] = set()
    cfgs = {c.id: c for c in load_sources(enabled_only=False)}
    for sid in source_ids:
        names |= {str(n) for n in (cfgs[sid].params or {}).get("ignore_names", DEFAULT_GKG_IGNORE)}
    out = set()
    for n in names:
        hit = canon.canonical(n)
        if hit:
            out.add(hit[0])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="delete the rows (default: dry run)")
    args = ap.parse_args(argv)
    setup_logging(quiet=True)

    sources = gkg_sources()
    if not sources:
        console.print("No GDELT GKG sources configured; nothing to do.")
        return 0
    terms = sorted(boilerplate_terms(sources))
    db = get_db()
    total = 0
    with Progress(TextColumn("[bold]{task.description:<28}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                  TimeElapsedColumn(), console=console) as progress:
        task = progress.add_task("checking terms", total=len(terms))
        for term in terms:
            progress.update(task, description=term[:28])
            n = db.scalar("SELECT count(*) FROM term_obs WHERE term_id = ? AND list_contains(?, source)",
                          [term, sources]) or 0
            if n:
                total += n
                if args.apply:
                    db.execute("DELETE FROM term_obs WHERE term_id = ? AND list_contains(?, source)", [term, sources])
                progress.console.print(f"  {term}: {n:,} rows" + (" deleted" if args.apply else ""))
            progress.advance(task)
    verb = "Deleted" if args.apply else "Would delete"
    console.print(f"{verb} {total:,} term-count rows from {', '.join(sources)}."
                  + ("" if args.apply else " Run with --apply to delete."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
