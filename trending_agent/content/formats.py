"""
trending_agent/content/formats.py

One prompt, one JSON shape and one rules-based fallback per format.

    thread      3-5 short posts (Bluesky / Mastodon)
    blog        600-900 word post with fixed sections
    youtube     title options + outline + spoken script
    short       45-second vertical video script
    newsletter  one 120-180 word item

A Draft keeps [n] citation markers; they become links only when rendered for a channel.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from trending_agent.content.factpack import FactPack

SYSTEM = """You write short, accurate content about trending topics for an independent creator.
Rules:
- Use ONLY the facts, numbers and headlines given. Never invent names, quotes, numbers, dates or links.
- Cite headlines as [n] right after the claim they support. Every factual sentence needs one.
- Say it in your own words: do not copy headline wording, and quote at most 8 words.
- No URLs (links are added for you) and no hashtags inside the text.
- If the read is early or confidence is low, say that it is early.
- Plain, direct voice. No hype words (game-changer, revolutionary, unprecedented, must-see) and no emojis.
Reply with one JSON object only."""

INSTRUCTIONS = {
    "thread": ('Write a thread of {posts_min}-{posts_max} posts for Bluesky. Each post at most {max_chars} '
               'characters, counting each [n] as 15 characters. Post 1: what is happening and why now. '
               'Last post: what to watch next.\n'
               'JSON: {{"title": "short internal title", "posts": ["...", "..."], "hashtags": ["Tag1", "Tag2"]}}'),
    "blog": ('Write a blog post of {words_min}-{words_max} words in Markdown. Open with a one-paragraph summary, '
             'then these "## " sections: What is happening, Why now, Who should care, What to watch next.\n'
             'JSON: {{"title": "...", "body": "markdown"}}'),
    "youtube": ('Plan a YouTube video: {titles} title options under 70 characters, an outline of 5-8 sections, '
                'and a full spoken script of {words_min}-{words_max} words that follows the outline. Spoken style; '
                'numbers as digits; mark anything the presenter must check or add as [FILL IN: ...]. '
                'End with a short like/subscribe line.\n'
                'JSON: {{"titles": ["..."], "outline": ["..."], "script": "..."}}'),
    "short": ('Write a {seconds}-second vertical video script of {words_min}-{words_max} spoken words. '
              'The hook is one line under 12 words.\n'
              'JSON: {{"title": "...", "hook": "...", "script": "..."}}'),
    "newsletter": ('Write a newsletter item of {words_min}-{words_max} words: one short paragraph, then a '
                   'sentence starting "Why it matters:".\n'
                   'JSON: {{"title": "one-line headline", "body": "..."}}'),
}

CITE = re.compile(r"\[(\d{1,2})\]")
POST_SEP = "\n\n---\n\n"


@dataclass
class Draft:
    format: str
    title: str
    body: str                                   # markdown with [n] markers
    parts: list[str] = field(default_factory=list)   # thread posts / youtube title options
    hashtags: list[str] = field(default_factory=list)
    method: str = "fallback"                    # llm | fallback
    model: str = ""

    def cited(self) -> set[int]:
        return {int(m) for m in CITE.findall(self.body + " " + " ".join(self.parts))}


def _range(spec: dict, key: str, default: tuple[int, int]) -> tuple[int, int]:
    v = spec.get(key, default)
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return int(v[0]), int(v[1])
    return int(v), int(v)


def prompt_for(fmt: str, pack: FactPack, spec: dict[str, Any]) -> str:
    pmin, pmax = _range(spec, "posts", (3, 5))
    wmin, wmax = _range(spec, "words", (100, 200))
    text = INSTRUCTIONS[fmt].format(posts_min=pmin, posts_max=pmax, max_chars=int(spec.get("max_chars", 300)),
                                    words_min=wmin, words_max=wmax, titles=int(spec.get("titles", 3)),
                                    seconds=int(spec.get("seconds", 45)))
    return f"{pack.prompt_text()}\n\nTASK ({fmt}):\n{text}"


# ---------------------------------------------------------------- parsing --

def _s(v: Any) -> str:
    if isinstance(v, list):
        v = "\n".join(str(x) for x in v)
    return str(v or "").strip()


def _list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = [x for x in re.split(r"\n+", v) if x.strip()]
    return [_s(x).lstrip("-•*0123456789. ").strip() for x in (v or []) if _s(x)]


def from_json(fmt: str, data: dict[str, Any], model: str = "") -> Draft:
    """Model JSON -> Draft (tolerant of small shape slips)."""
    if fmt == "thread":
        posts = [_s(p) for p in (data.get("posts") or []) if _s(p)]
        tags = [re.sub(r"[^\w]", "", _s(t)) for t in (data.get("hashtags") or [])][:3]
        return Draft(fmt, _s(data.get("title")) or (posts[0][:60] if posts else ""), POST_SEP.join(posts),
                     posts, [t for t in tags if t], "llm", model)
    if fmt == "youtube":
        titles = _list(data.get("titles"))
        outline = _list(data.get("outline"))
        script = _s(data.get("script"))
        body = ("## Title options\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(titles, 1))
                + "\n\n## Outline\n" + "\n".join(f"- {o}" for o in outline) + "\n\n## Script\n\n" + script)
        return Draft(fmt, titles[0] if titles else "", body, titles, [], "llm", model)
    if fmt == "short":
        hook, script = _s(data.get("hook")), _s(data.get("script"))
        return Draft(fmt, _s(data.get("title")) or hook, f"**Hook:** {hook}\n\n{script}", [], [], "llm", model)
    return Draft(fmt, _s(data.get("title")), _s(data.get("body")), [], [], "llm", model)


def script_text(d: Draft) -> str:
    """The words that count toward a format's length (script only for video formats)."""
    if d.format == "youtube":
        return d.body.split("## Script", 1)[-1]
    if d.format == "short":
        return d.body.replace("**Hook:**", "")
    return d.body


# --------------------------------------------------------------- fallback --
# Reader-facing skeletons. Creator-only context (angle, raw numbers, risk) goes in the file's notes,
# not in the text, because these may be posted.

def _cite(pack: FactPack, n: int = 1) -> str:
    return f" [{n}]" if any(h.n == n for h in pack.headlines) else ""


def _outlets(pack: FactPack, k: int = 3) -> str:
    seen: list[str] = []
    for h in pack.headlines:
        d = domain(h.url)
        if d and d not in seen:
            seen.append(d)
    return ", ".join(seen[:k])


def _coverage(pack: FactPack) -> str:
    out = _outlets(pack)
    return f"Coverage is coming from {out} and others" if out else "Coverage is building across several outlets"


def _why(pack: FactPack) -> str:
    if pack.note_method == "llm" and pack.why_now:
        return pack.why_now.rstrip(".") + "."
    m = pack.facts.get("mentions in the last 24 h")
    if m:
        return f"It picked up {m} mentions in the last 24 hours, far above normal."
    return "Mentions are running far above their usual level."


def _next(pack: FactPack) -> str:
    if pack.note_method == "llm" and pack.watch_next:
        return pack.watch_next.rstrip(".") + "."
    return {"accelerating": "It is still speeding up, so expect more coverage over the next day or two.",
            "growing": "It is still growing; a second day of gains would confirm it."}.get(
        pack.outlook, "Watch whether it holds for another day.")


def _early(pack: FactPack) -> str:
    return " This is an early read." if pack.provisional or pack.confidence == "low" else ""


def fallback(fmt: str, pack: FactPack, spec: dict[str, Any]) -> Draft:
    """Plain draft straight from the fact pack (no LLM). Short by design: a starting point to edit."""
    label = pack.label
    why, nxt = _why(pack), _next(pack)
    c1, c2 = _cite(pack, 1), _cite(pack, 2) or _cite(pack, 1)
    if fmt == "thread":
        posts = [f"{label} is picking up fast.{c1}{_early(pack)}",
                 f"{_coverage(pack)}.{c2} {why}",
                 f"What to watch: {nxt}"]
        posts = [p[: int(spec.get("max_chars", 300)) - 1] for p in posts]
        return Draft(fmt, f"{label} thread", POST_SEP.join(posts), posts, [], "fallback")
    if fmt == "blog":
        bullets = "\n".join(f"- {domain(h.url)} [{h.n}]" for h in pack.headlines[:4]) or "- (no sources)"
        body = (f"{label} is drawing far more attention than usual.{c1}{_early(pack)}\n\n"
                f"## What is happening\n\n[FILL IN: two or three sentences in your words, from the sources]\n\n"
                f"{bullets}\n\n## Why now\n\n{why}{c2}\n\n"
                f"## Who should care\n\n[FILL IN: who this affects and why]\n\n## What to watch next\n\n{nxt}\n")
        return Draft(fmt, f"{label}: what is happening and why it matters", body, [], [], "fallback")
    if fmt == "youtube":
        titles = [f"{label}: what is going on", f"Why everyone is suddenly talking about {label}",
                  f"{label} explained in 5 minutes"][: int(spec.get("titles", 3))]
        outline = ["Hook: what just happened", "Background", "Why now", "Who it affects", "What to watch next",
                   "Wrap-up and call to action"]
        script = (f"[FILL IN: hook about {label}]\n\n{_coverage(pack)}.{c1}\n\n{why}{c2}\n\n"
                  f"[FILL IN: background and who it affects]\n\nWhat to watch next: {nxt}\n\n"
                  "If this helped, hit like and subscribe for the next one.")
        body = ("## Title options\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(titles, 1))
                + "\n\n## Outline\n" + "\n".join(f"- {o}" for o in outline) + "\n\n## Script\n\n" + script)
        return Draft(fmt, titles[0], body, titles, [], "fallback")
    if fmt == "short":
        hook = f"{label} is suddenly everywhere. Here's why."
        script = f"{_coverage(pack)}.{c1} {why}{c2} {nxt}"
        return Draft(fmt, hook, f"**Hook:** {hook}\n\n{script}", [], [], "fallback")
    body = (f"{label} is getting far more attention than usual.{c1} {why}{c2}{_early(pack)}\n\n"
            f"Why it matters: [FILL IN: one sentence for your readers]")
    return Draft(fmt, f"{label} is rising", body, [], [], "fallback")


# ---------------------------------------------------------------- render --

def domain(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host.removeprefix("www.")


def render_markdown(text: str, pack_urls: dict[int, str]) -> str:
    """[n] -> [domain](url) for files, WordPress and Discord."""
    def sub(m: re.Match) -> str:
        url = pack_urls.get(int(m.group(1)))
        return f" ([{domain(url)}]({url}))" if url else ""
    return re.sub(r"\s?\[(\d{1,2})\]", sub, text)


def render_plain(text: str, pack_urls: dict[int, str]) -> str:
    """[n] -> full URL (Mastodon counts every link as 23 characters)."""
    return re.sub(r"\[(\d{1,2})\]", lambda m: pack_urls.get(int(m.group(1)), ""), text).replace("  ", " ").strip()
