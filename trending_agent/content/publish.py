"""
trending_agent/content/publish.py

Send an approved draft to its channels (config/content.yaml format_channels + publish).

    bluesky    threads, links as clickable "↗domain" facets      BLUESKY_HANDLE, BLUESKY_APP_PASSWORD
    mastodon   threads (Idempotency-Key per post)                 MASTODON_URL, MASTODON_TOKEN
    wordpress  blog posts, created as drafts by default           WP_URL, WP_USER, WP_APP_PASSWORD
    discord    newsletter items via webhook                       DISCORD_WEBHOOK_URL

    results = publish_item(db, "2026-11-28-nba-cup-thread")              # all channels for the format
    preview = publish_item(db, item_id, dry_run=True)                    # rendered text, nothing sent

Posting is never retried automatically: a timeout after the server accepted a post would
post it twice. A thread that fails halfway is recorded as partial and not re-sent.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from trending_agent.content.config import ContentConfig, load_content_config
from trending_agent.content.formats import (
    POST_SEP,
    domain,
    render_markdown,
    render_plain,
)
from trending_agent.content.guard import FILL_IN
from trending_agent.content.store import (
    ContentError,
    ContentItem,
    get_item,
    save_item,
    sync_from_file,
)
from trending_agent.core.config import secret
from trending_agent.core.logging_setup import get_logger, redact

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)

BSKY = "https://bsky.social/xrpc"
KEYS = {"bluesky": ["BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD"], "mastodon": ["MASTODON_URL", "MASTODON_TOKEN"],
        "wordpress": ["WP_URL", "WP_USER", "WP_APP_PASSWORD"], "discord": ["DISCORD_WEBHOOK_URL"]}


class PublishError(RuntimeError):
    pass


@dataclass
class ChannelResult:
    channel: str
    status: str                       # posted | preview | skipped | error | partial
    url: str = ""
    detail: str = ""
    texts: list[str] = field(default_factory=list)


def missing_keys(channel: str) -> list[str]:
    return [k for k in KEYS.get(channel, []) if not secret(k)]


def _posts(item: ContentItem) -> list[str]:
    if item.format == "thread":
        return [p for p in (item.parts or item.body.split(POST_SEP)) if p.strip()]
    return [item.body]


# ---------------------------------------------------------------- bluesky --

def bsky_post(text: str, urls: dict[int, str], tags: list[str] | None = None) -> dict[str, Any]:
    """Text + facets: [n] -> ' ↗domain' linked to the source; '#Tag' tag facets."""
    out, facets = "", []
    pos = 0
    for m in re.finditer(r"\s?\[(\d{1,2})\]", text):
        out += text[pos:m.start()]
        url = urls.get(int(m.group(1)))
        if url:
            label = f"↗{domain(url)}"
            out += " "
            start = len(out.encode("utf-8"))
            out += label
            facets.append({"index": {"byteStart": start, "byteEnd": len(out.encode("utf-8"))},
                           "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url}]})
        pos = m.end()
    out += text[pos:]
    for tag in tags or []:
        piece = f" #{tag}"
        if len(out) + len(piece) > 300:
            break
        start = len(out.encode("utf-8")) + 1
        out += piece
        facets.append({"index": {"byteStart": start, "byteEnd": len(out.encode("utf-8"))},
                       "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag}]})
    return {"text": out.strip(), "facets": facets}


def _bluesky(item: ContentItem, client: httpx.Client, opts: dict, dry_run: bool) -> ChannelResult:
    urls, tags = item.urls(), item.pack.get("_hashtags") or []
    posts = _posts(item)
    records = [bsky_post(p, urls, tags if i == len(posts) - 1 else None) for i, p in enumerate(posts)]
    texts = [r["text"] for r in records]
    if dry_run:
        return ChannelResult("bluesky", "preview", texts=texts)
    handle = secret("BLUESKY_HANDLE").lstrip("@")
    s = client.post(f"{BSKY}/com.atproto.server.createSession",
                    json={"identifier": handle, "password": secret("BLUESKY_APP_PASSWORD")})
    s.raise_for_status()
    sess = s.json()
    auth = {"Authorization": f"Bearer {sess['accessJwt']}"}
    did = sess["did"]
    root = parent = None
    done: list[dict] = []
    for rec in records:
        record = {"$type": "app.bsky.feed.post", "text": rec["text"],
                  "createdAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"), "langs": ["en"]}
        if rec["facets"]:
            record["facets"] = rec["facets"]
        if parent:
            record["reply"] = {"root": root, "parent": parent}
        try:
            r = client.post(f"{BSKY}/com.atproto.repo.createRecord", headers=auth,
                            json={"repo": did, "collection": "app.bsky.feed.post", "record": record})
            r.raise_for_status()
        except httpx.HTTPError as e:
            if done:
                return ChannelResult("bluesky", "partial", _bsky_url(handle, done[0]["uri"]),
                                     f"posted {len(done)} of {len(records)}: {e}", texts)
            raise
        ref = {"uri": r.json()["uri"], "cid": r.json()["cid"]}
        done.append(ref)
        root = root or ref
        parent = ref
    return ChannelResult("bluesky", "posted", _bsky_url(handle, done[0]["uri"]),
                         ",".join(d["uri"] for d in done), texts)


def _bsky_url(handle: str, uri: str) -> str:
    return f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}"


# --------------------------------------------------------------- mastodon --

def _mastodon(item: ContentItem, client: httpx.Client, opts: dict, dry_run: bool) -> ChannelResult:
    urls, tags = item.urls(), item.pack.get("_hashtags") or []
    posts = [render_plain(p, urls) for p in _posts(item)]
    if tags and posts:
        posts[-1] += "\n\n" + " ".join(f"#{t}" for t in tags)
    if dry_run:
        return ChannelResult("mastodon", "preview", texts=posts)
    base = secret("MASTODON_URL").rstrip("/")
    auth = {"Authorization": f"Bearer {secret('MASTODON_TOKEN')}"}
    reply_to, first_url, ids = None, "", []
    for i, text in enumerate(posts):
        data = {"status": text, "visibility": opts.get("visibility", "public")}
        if reply_to:
            data["in_reply_to_id"] = reply_to
        try:
            r = client.post(f"{base}/api/v1/statuses", headers={**auth, "Idempotency-Key": f"{item.id}-{i}"},
                            data=data)
            r.raise_for_status()
        except httpx.HTTPError as e:
            if ids:
                return ChannelResult("mastodon", "partial", first_url, f"posted {len(ids)} of {len(posts)}: {e}",
                                     posts)
            raise
        st = r.json()
        reply_to = st["id"]
        ids.append(st["id"])
        first_url = first_url or st.get("url", "")
    return ChannelResult("mastodon", "posted", first_url, ",".join(ids), posts)


# -------------------------------------------------------------- wordpress --

def md_to_html(md: str) -> str:
    """Small Markdown -> HTML: headings, paragraphs, lists, bold, italics, links."""
    def inline(s: str) -> str:
        s = _html.escape(s, quote=False)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", lambda m: f'<a href="{_html.escape(m.group(2))}">'
                   f"{m.group(1)}</a>", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        return re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
    out, para, lst = [], [], []

    def flush():
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()
        if lst:
            out.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in lst) + "</ul>")
            lst.clear()
    for line in md.splitlines():
        s = line.strip()
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush()
            n = min(len(m.group(1)) + 1, 6)            # the post title is the h1
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
        elif re.match(r"^[-*]\s+", s):
            if para:
                flush()
            lst.append(re.sub(r"^[-*]\s+", "", s))
        elif not s:
            flush()
        else:
            if lst:
                flush()
            para.append(s)
    flush()
    return "\n".join(out)


def _wordpress(item: ContentItem, client: httpx.Client, opts: dict, dry_run: bool) -> ChannelResult:
    body = render_markdown(item.body, item.urls())
    content = md_to_html(body)
    if dry_run:
        return ChannelResult("wordpress", "preview", texts=[content])
    base = secret("WP_URL").rstrip("/")
    r = client.post(f"{base}/wp-json/wp/v2/posts", auth=(secret("WP_USER"), secret("WP_APP_PASSWORD")),
                    json={"title": item.title, "content": content, "status": opts.get("status", "draft")})
    r.raise_for_status()
    d = r.json()
    return ChannelResult("wordpress", "posted", d.get("link", ""), str(d.get("id", "")), [content])


# ---------------------------------------------------------------- discord --

def _discord(item: ContentItem, client: httpx.Client, opts: dict, dry_run: bool) -> ChannelResult:
    text = f"**{item.title}**\n\n{render_markdown(item.body, item.urls())}"[:1990]
    if dry_run:
        return ChannelResult("discord", "preview", texts=[text])
    url = secret("DISCORD_WEBHOOK_URL")
    r = client.post(url, params={"wait": "true"}, json={"content": text, "allowed_mentions": {"parse": []}})
    r.raise_for_status()
    msg_id = (r.json() or {}).get("id", "") if r.content else ""
    return ChannelResult("discord", "posted", "", str(msg_id), [text])


SENDERS = {"bluesky": _bluesky, "mastodon": _mastodon, "wordpress": _wordpress, "discord": _discord}


# ------------------------------------------------------------------ main --

def publish_item(db: Database, item_id: str, channels: list[str] | None = None, dry_run: bool = False,
                 client: httpx.Client | None = None, cfg: ContentConfig | None = None) -> list[ChannelResult]:
    cfg = cfg or load_content_config()
    item = get_item(db, item_id)
    if item is None:
        raise ContentError(f"no content item {item_id!r}")
    item = sync_from_file(db, item)
    targets = channels or cfg.format_channels.get(item.format, [])
    if not targets:
        raise ContentError(f"no channels for {item.format} (config/content.yaml format_channels); "
                           f"the draft file is the deliverable: {item.path}")
    if not dry_run:
        if item.status == "rejected":
            raise ContentError(f"{item.id} was rejected")
        if cfg.require_approval and item.status not in ("approved", "published"):
            raise ContentError(f"{item.id} is {item.status}; approve it first (trend content approve {item.id})")
        if item.errors and item.status != "approved":          # approved with --force = your call
            raise ContentError(f"{item.id} has problems: " + "; ".join(c["msg"] for c in item.errors))
        if FILL_IN.search(item.body):
            raise ContentError(f"{item.id} still has [FILL IN] spots")
    own = client is None
    client = client or httpx.Client(timeout=30, headers={"User-Agent": "trending-agent/0.3"})
    results: list[ChannelResult] = []
    try:
        for ch in targets:
            if ch not in SENDERS:
                results.append(ChannelResult(ch, "skipped", detail="unknown channel"))
                continue
            if ch in item.publish_refs and not dry_run:
                results.append(ChannelResult(ch, "skipped", item.publish_refs[ch].get("url", ""), "already posted"))
                continue
            if not dry_run and not cfg.channel_on(ch):
                results.append(ChannelResult(ch, "skipped", detail=f"off (config/content.yaml publish.{ch})"))
                continue
            if not dry_run and missing_keys(ch):
                results.append(ChannelResult(ch, "skipped", detail=f"missing {', '.join(missing_keys(ch))} in .env"))
                continue
            try:
                res = SENDERS[ch](item, client, cfg.channel_opts(ch), dry_run)
            except (httpx.HTTPError, KeyError, ValueError) as e:
                code = getattr(getattr(e, "response", None), "status_code", None)
                res = ChannelResult(ch, "error", detail=redact(f"HTTP {code}" if code else f"{type(e).__name__}: {e}"))
            results.append(res)
            if res.status in ("posted", "partial"):
                item.publish_refs[ch] = {"url": res.url, "ref": res.detail if res.status == "posted" else "",
                                         "partial": res.status == "partial",
                                         "at": datetime.now(UTC).isoformat()}
                log.info("published %s to %s: %s", item.id, ch, res.url or res.status)
            elif res.status == "error":
                log.warning("publish %s to %s failed: %s", item.id, ch, res.detail)
    finally:
        if own:
            client.close()
    if not dry_run and any(r.status in ("posted", "partial") for r in results):
        item.status = "published"
        item.published_at = item.published_at or datetime.now(UTC)
        save_item(db, item)
        _mark_acted_on(db, item)
    return results


def _mark_acted_on(db: Database, item: ContentItem) -> None:
    """Publishing counts as acting on the trend in the review log / decision gate."""
    try:
        from trending_agent.output.review import save_review, sync_review_log
        old = db.query("SELECT notes FROM reviews WHERE day = ? AND trend_id = ?", [item.day, item.trend_id])
        url = next((r.get("url") for r in item.publish_refs.values() if r.get("url")), "")
        note = f"content: {item.format}" + (f" {url}" if url else "")
        prev = (old[0]["notes"] or "") if old else ""
        notes = prev if note in prev else (f"{prev}; {note}" if prev else note)
        save_review(db, item.day, item.trend_id, item.label, acted_on="y", notes=notes)
        sync_review_log(db)
    except Exception:
        log.warning("published, but the review log could not be updated", exc_info=True)
