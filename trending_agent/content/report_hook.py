"""
trending_agent/content/report_hook.py

"Drafts ready" section in the daily report. The report shows it when drafts already exist,
and `trend content` adds or refreshes it in that day's .md / .html files afterwards
(content runs after the 07:00 report).
"""
from __future__ import annotations

import html
import re
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from trending_agent.content.store import ContentItem
    from trending_agent.storage.db import Database

START, END = "<!-- content:start -->", "<!-- content:end -->"
ICON = {"draft": "📝", "needs_fix": "⚠️", "approved": "✅", "published": "📣", "rejected": "✖"}


def drafts_markdown(items: list[ContentItem], day: date) -> list[str]:
    if not items:
        return []
    L = [START, "## Drafts ready", "",
         f"Files: `data/content/{day:%Y-%m-%d}/` · review with `trend content list` or the dashboard's Content page.", "",
         "| | Draft | Trend | Format | Status |", "|---|---|---|---|---|"]
    for it in items:
        note = f" — {it.errors[0]['msg']}" if it.errors else ""
        L.append(f"| {ICON.get(it.status, '')} | `{it.id}` | {it.label} | {it.format} | {it.status}{note} |")
    return L + ["", END, ""]


def drafts_html(items: list[ContentItem]) -> str:
    if not items:
        return ""
    rows = "".join(f"<li>{ICON.get(i.status, '')} <b>{html.escape(i.title or i.id)}</b> · {html.escape(i.label)} · "
                   f"{i.format} · {i.status}</li>" for i in items)
    return (f"{START}<section class='drafts'><h2>Drafts ready</h2><p>Review at <a href='/content'>/content</a> "
            f"or with <code>trend content list</code>.</p><ul>{rows}</ul></section>{END}")


def _replace(text: str, block: str, anchor: str) -> str:
    if START in text and END in text:
        return re.sub(re.escape(START) + r".*?" + re.escape(END) + r"\n*", block, text, flags=re.DOTALL)
    i = text.find(anchor)
    return text[:i] + block + text[i:] if i >= 0 else text + "\n" + block


def add_to_report(db: Database, day: date) -> list[Path]:
    from trending_agent.content.store import list_items
    from trending_agent.core.config import get_settings
    items = list_items(db, day=day)
    folder = Path(get_settings().paths.reports_dir)
    done = []
    md = folder / f"{day:%Y-%m-%d}.md"
    if md.exists() and items:
        md.write_text(_replace(md.read_text(encoding="utf-8"), "\n".join(drafts_markdown(items, day)),
                               "## Watchlist movers"), encoding="utf-8")
        done.append(md)
    page = folder / f"{day:%Y-%m-%d}.html"
    if page.exists() and items:
        page.write_text(_replace(page.read_text(encoding="utf-8"), drafts_html(items), "</main>"), encoding="utf-8")
        done.append(page)
    return done
