"""
trending_agent/content/store.py

Drafts in the database (content_items) and as editable Markdown files in
data/content/<day>/<id>.md. Edit the file, and the next approve / publish / show
reads your edits back in and re-checks them.

    item = save_item(db, ContentItem(...))
    items = list_items(db, day=date.today())
    set_status(db, item.id, "approved")
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trending_agent.content.factpack import FactPack, Headline
from trending_agent.content.formats import POST_SEP, Draft
from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

STATUSES = ("draft", "needs_fix", "approved", "published", "rejected")
COLUMNS = ("id", "day", "trend_id", "label", "format", "angle", "status", "title", "body", "parts", "pack",
           "checks", "method", "model", "simhash", "path", "created_at", "updated_at", "published_at",
           "publish_refs", "metrics")
JSON_COLS = ("parts", "pack", "checks", "publish_refs", "metrics")


class ContentError(ValueError):
    pass


@dataclass
class ContentItem:
    id: str
    day: date
    trend_id: str
    label: str
    format: str
    angle: str = ""
    status: str = "draft"
    title: str = ""
    body: str = ""
    parts: list[str] = field(default_factory=list)
    pack: dict[str, Any] = field(default_factory=dict)
    checks: list[dict] = field(default_factory=list)
    method: str = "fallback"
    model: str = ""
    simhash: int | None = None
    path: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None
    publish_refs: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[dict]:
        return [c for c in self.checks if c.get("level") == "error"]

    def draft(self) -> Draft:
        return Draft(self.format, self.title, self.body, list(self.parts), list(self.pack.get("_hashtags") or []),
                     self.method, self.model)

    def factpack(self) -> FactPack:
        p = dict(self.pack)
        heads = [Headline(**h) for h in p.pop("headlines", [])]
        p.pop("_hashtags", None)
        p["day"] = date.fromisoformat(p["day"]) if isinstance(p.get("day"), str) else (p.get("day") or self.day)
        return FactPack(**{**p, "headlines": heads})

    def urls(self) -> dict[int, str]:
        return {int(h["n"]): h["url"] for h in self.pack.get("headlines", []) if h.get("url")}

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, (date, datetime)):
                d[k] = v.isoformat()
        d["simhash"] = str(self.simhash) if self.simhash is not None else None
        return d


def slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:n].strip("-") or "trend"


def item_id(day: date, label: str, fmt: str) -> str:
    return f"{day:%Y-%m-%d}-{slug(label)}-{fmt}"


def content_dir(day: date) -> Path:
    from trending_agent.core.config import get_settings
    return Path(get_settings().paths.data_dir) / "content" / f"{day:%Y-%m-%d}"


# ---------------------------------------------------------------- db rows --

def _from_row(r: dict[str, Any]) -> ContentItem:
    r = dict(r)
    for k in JSON_COLS:
        v = r.get(k)
        if isinstance(v, str):
            try:
                r[k] = json.loads(v)
            except ValueError:
                r[k] = None
        if r.get(k) is None:
            r[k] = [] if k in ("parts", "checks") else {}
    return ContentItem(**{k: r.get(k) for k in COLUMNS if k in r})


def _row(item: ContentItem) -> list[Any]:
    out = []
    for k in COLUMNS:
        v = getattr(item, k)
        out.append(json.dumps(v, default=str) if k in JSON_COLS else v)
    return out


def save_item(db: Database, item: ContentItem, write: bool = True) -> ContentItem:
    now = datetime.now(UTC)
    item.created_at = item.created_at or now
    item.updated_at = now
    if item.status not in STATUSES:
        raise ContentError(f"unknown status {item.status!r}")
    if write:
        item.path = str(write_file(item))
    cols = ", ".join(COLUMNS)
    marks = ", ".join("?" for _ in COLUMNS)
    upd = ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c not in ("id", "created_at"))
    db.execute(f"INSERT INTO content_items ({cols}) VALUES ({marks}) ON CONFLICT (id) DO UPDATE SET {upd}",
               _row(item))
    return item


def get_item(db: Database, item_id_: str) -> ContentItem | None:
    rows = db.query("SELECT * FROM content_items WHERE id = ?", [item_id_])
    return _from_row(rows[0]) if rows else None


def find_item(db: Database, day: date, trend_id: str, fmt: str) -> ContentItem | None:
    rows = db.query("SELECT * FROM content_items WHERE day = ? AND trend_id = ? AND format = ?", [day, trend_id, fmt])
    return _from_row(rows[0]) if rows else None


def list_items(db: Database, day: date | None = None, status: str | None = None, since: date | None = None,
               fmt: str | None = None, limit: int = 200) -> list[ContentItem]:
    sql, params = "SELECT * FROM content_items WHERE 1=1", []
    if day:
        sql += " AND day = ?"
        params.append(day)
    if since:
        sql += " AND day >= ?"
        params.append(since)
    if status:
        sql += " AND status = ?"
        params.append(status)
    if fmt:
        sql += " AND format = ?"
        params.append(fmt)
    sql += f" ORDER BY day DESC, created_at DESC LIMIT {int(limit)}"
    return [_from_row(r) for r in db.query(sql, params)]


def recent_for_trend(db: Database, trend_id: str, before: date, days: int) -> list[ContentItem]:
    rows = db.query("SELECT * FROM content_items WHERE trend_id = ? AND day < ? AND day >= ? AND status != 'rejected'",
                    [trend_id, before, before - timedelta(days=days)])
    return [_from_row(r) for r in rows]


def recent_hashes(db: Database, fmt: str, since: date, exclude_id: str = "") -> list[tuple[str, int]]:
    rows = db.query("SELECT id, simhash FROM content_items WHERE format = ? AND day >= ? AND simhash IS NOT NULL "
                    "AND id != ? AND status != 'rejected'", [fmt, since, exclude_id])
    return [(r["id"], int(r["simhash"])) for r in rows]


def set_status(db: Database, item_id_: str, status: str, force: bool = False) -> ContentItem:
    if status not in STATUSES:
        raise ContentError(f"status must be one of {', '.join(STATUSES)}")
    item = get_item(db, item_id_)
    if item is None:
        raise ContentError(f"no content item {item_id_!r}")
    item = sync_from_file(db, item)
    if item.status == "published" and status != "published":
        raise ContentError(f"{item.id} is already published")
    if status == "approved" and item.errors and not force:
        raise ContentError(f"{item.id} has {len(item.errors)} problem(s): "
                           + "; ".join(c["msg"] for c in item.errors) + " (fix the file, or use --force)")
    item.status = status
    return save_item(db, item)


# ------------------------------------------------------------------ files --

def write_file(item: ContentItem) -> Path:
    folder = content_dir(item.day)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{item.id}.md"
    tags = item.pack.get("_hashtags") or []
    front = [
        "---",
        f"id: {item.id}",
        f"trend: {item.label} ({item.trend_id})",
        f"format: {item.format}",
        f"angle: {item.angle}",
        f"status: {item.status}",
        f"written_by: {item.method}{' (' + item.model + ')' if item.model else ''}",
    ]
    if tags:
        front.append("hashtags: " + " ".join(f"#{t}" for t in tags))
    for c in item.checks:
        front.append(f"# {c['level'].upper()} {c['check']}: {c['msg']}")
    front.append("---")
    sources = [f"{h['n']}. [{h['title']}]({h['url']}) - {h['source']}" for h in item.pack.get("headlines", [])]
    pk = item.pack
    notes = [f"{k}: {pk.get(k)}" for k in ("why_now", "angle_text", "watch_next", "risk") if pk.get(k)]
    notes += [f"{k}: {v}" for k, v in (pk.get("facts") or {}).items()]
    notes_block = ("\n\n<!-- Notes for you (not published):\n" + "\n".join("  " + n.replace("--", "-") for n in notes)
                   + "\n-->") if notes else ""
    hint = ("<!-- Edit the title and text, then `trend content approve " + item.id + "`. Keep [n] markers: "
            "they become links. " + ("Posts are separated by a line with ---. " if item.format == "thread" else "")
            + "Everything from '## Sources' down is ignored. -->")
    text = "\n".join(front) + f"\n\n# {item.title}\n\n{hint}{notes_block}\n\n{item.body.strip()}\n\n## Sources\n\n" + \
        ("\n".join(sources) or "_none_") + "\n"
    path.write_text(text, encoding="utf-8")
    return path


_HINT = re.compile(r"<!--.*?-->", re.DOTALL)


def parse_file(text: str, fmt: str) -> tuple[str, str, list[str]]:
    """(title, body, parts) from an edited draft file."""
    body = text
    if body.startswith("---"):
        end = body.find("\n---", 3)
        body = body[end + 4:] if end >= 0 else body
    body = body.rsplit("\n## Sources", 1)[0]
    body = _HINT.sub("", body).strip()
    title = ""
    if body.startswith("# "):
        first, _, rest = body.partition("\n")
        title, body = first[2:].strip(), rest.strip()
    parts: list[str] = []
    if fmt == "thread":
        parts = [p.strip() for p in re.split(r"\n\s*---\s*\n", body) if p.strip()]
        body = POST_SEP.join(parts)
    elif fmt == "youtube":
        m = re.search(r"## Title options\s*\n(.*?)(?:\n## |\Z)", body, re.DOTALL)
        if m:
            parts = [re.sub(r"^\s*\d+[.)]\s*", "", x).strip() for x in m.group(1).splitlines() if x.strip()]
    return title, body, parts


def sync_from_file(db: Database, item: ContentItem) -> ContentItem:
    """Read hand edits back from the draft file and re-check them."""
    if not item.path or item.status == "published":
        return item
    path = Path(item.path)
    if not path.exists():
        return item
    title, body, parts = parse_file(path.read_text(encoding="utf-8"), item.format)
    if (title or item.title) == item.title and body == item.body.strip() and (parts or item.parts) == item.parts:
        return item
    from trending_agent.content.config import load_content_config
    from trending_agent.content.guard import check
    from trending_agent.processing.dedupe import simhash
    item.title, item.body = title or item.title, body
    if parts:
        item.parts = parts
    item.method = "edited"
    item.checks = check(item.draft(), item.factpack(), load_content_config().spec(item.format),
                        enforce_minimums=False)
    item.simhash = simhash(item.body)
    if item.status in ("draft", "needs_fix"):
        item.status = "needs_fix" if item.errors else "draft"
    elif item.status == "approved" and item.errors:
        item.status = "needs_fix"                 # edited after approval and now fails a check: approve again
    log.info("content %s: read your edits from %s", item.id, path)
    return save_item(db, item)


def update_text(db: Database, item_id_: str, title: str | None = None, body: str | None = None) -> ContentItem:
    """Edit a draft's text (dashboard), re-check it and rewrite its file."""
    from trending_agent.content.config import load_content_config
    from trending_agent.content.guard import check
    from trending_agent.processing.dedupe import simhash
    item = get_item(db, item_id_)
    if item is None:
        raise ContentError(f"no content item {item_id_!r}")
    if item.status == "published":
        raise ContentError(f"{item.id} is already published")
    if title is not None:
        item.title = title.strip()
    if body is not None:
        _, new_body, parts = parse_file(f"# {item.title}\n\n{body}", item.format)
        item.body = new_body
        if item.format == "thread" or parts:
            item.parts = parts
    item.method = "edited"
    item.checks = check(item.draft(), item.factpack(), load_content_config().spec(item.format), enforce_minimums=False)
    item.simhash = simhash(item.body)
    if item.status in ("draft", "needs_fix", "approved"):
        item.status = "needs_fix" if item.errors else ("approved" if item.status == "approved" else "draft")
    return save_item(db, item)
