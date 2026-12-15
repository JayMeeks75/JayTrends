"""
trending_agent/content/guard.py

Checks a draft against its fact pack before it is saved. A draft with any "error"
is stored as needs_fix (with the reasons); "warn" items are shown but don't block.

    problems = check(draft, pack, spec)
    [{"level": "error", "check": "numbers", "msg": "numbers not in the facts: 37"}]
"""
from __future__ import annotations

import re
from typing import Any

from trending_agent.content.factpack import FactPack, numbers_in
from trending_agent.content.formats import CITE, Draft, domain, script_text

URL = re.compile(r"https?://[^\s)\]>\"']+")
WORD = re.compile(r"[\w']+", re.UNICODE)
HYPE = ("game-changer", "game changer", "revolutionary", "unprecedented", "must-see", "mind-blowing",
        "you won't believe", "insane", "jaw-dropping", "groundbreaking")
FILL_IN = re.compile(r"\[FILL IN:[^\]]*\]", re.IGNORECASE)
COPY_RUN = 8                     # this many words in a row from a headline = copied (or a whole 6+ word one)


def _err(check: str, msg: str) -> dict[str, str]:
    return {"level": "error", "check": check, "msg": msg}


def _warn(check: str, msg: str) -> dict[str, str]:
    return {"level": "warn", "check": check, "msg": msg}


def _range(spec: dict, key: str) -> tuple[int, int] | None:
    v = spec.get(key)
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return int(v[0]), int(v[1])
    return None


def words(text: str) -> int:
    return len(WORD.findall(FILL_IN.sub(" ", CITE.sub(" ", text or ""))))


def post_length(post: str, pack: FactPack) -> int:
    """Characters as Bluesky shows it: each [n] becomes ' ↗domain'."""
    def sub(m: re.Match) -> str:
        url = pack.url_for(int(m.group(1)))
        return f" ↗{domain(url)}" if url else ""
    return len(re.sub(r"\s?\[(\d{1,2})\]", sub, post))


def _shingles(text: str, n: int = COPY_RUN) -> set[tuple[str, ...]]:
    w = [x.lower() for x in WORD.findall(text or "")]
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def check(d: Draft, pack: FactPack, spec: dict[str, Any], enforce_minimums: bool | None = None) -> list[dict]:
    """All problems with a draft. Minimum lengths apply to LLM drafts only (fallbacks are skeletons)."""
    if enforce_minimums is None:
        enforce_minimums = d.method == "llm"
    out: list[dict] = []
    text = d.body + "\n" + "\n".join(d.parts if d.format == "thread" else [])
    if not d.body.strip():
        return [_err("empty", "the draft is empty")]

    # citations
    known = {h.n for h in pack.headlines}
    cited = d.cited()
    bad = sorted(cited - known)
    if bad:
        out.append(_err("citations", f"cites sources that don't exist: {', '.join(f'[{n}]' for n in bad)}"))
    if known and not cited & known:
        out.append(_err("citations", "no [n] source cited"))

    # links
    stray = sorted({u.rstrip(".,;") for u in URL.findall(text)} - pack.urls())
    if stray:
        out.append(_err("links", f"links that aren't in the sources: {', '.join(stray[:3])}"))

    # numbers
    clean = FILL_IN.sub(" ", CITE.sub(" ", text))
    extra = sorted(numbers_in(clean) - pack.allowed_numbers(), key=lambda s: (len(s), s))
    if extra:
        out.append(_err("numbers", f"numbers not in the facts: {', '.join(extra[:6])}"))

    # copying
    head: set[tuple[str, ...]] = set()
    for h in pack.headlines:
        n = len(WORD.findall(h.title))
        if n >= 6:
            head |= _shingles(h.title, min(COPY_RUN, n))
    mine = set().union(*(_shingles(clean, k) for k in {len(x) for x in head})) if head else set()
    copied = mine & head
    if copied:
        out.append(_err("copying", f"copies {COPY_RUN}+ words from a headline: \"{' '.join(next(iter(copied)))}\""))

    # length
    if d.format == "thread":
        posts = d.parts or [p for p in d.body.split("\n---\n") if p.strip()]
        rng = _range(spec, "posts") or (3, 5)
        if len(posts) > rng[1] or (enforce_minimums and len(posts) < rng[0]):
            out.append(_err("length", f"{len(posts)} posts (want {rng[0]}-{rng[1]})"))
        limit = int(spec.get("max_chars", 300))
        long_ = [i for i, p in enumerate(posts, 1) if post_length(p, pack) > limit]
        if long_:
            out.append(_err("length", f"post(s) {', '.join(map(str, long_))} over {limit} characters"))
    else:
        rng = _range(spec, "words")
        if rng:
            n = words(script_text(d))
            if n > rng[1] * 1.15 or (enforce_minimums and n < rng[0] * 0.85):
                out.append(_err("length", f"{n} words (want {rng[0]}-{rng[1]})"))

    # tone / leftovers
    low = text.lower()
    hype = [h for h in HYPE if h in low]
    if hype:
        out.append(_warn("tone", f"hype words: {', '.join(hype)}"))
    fills = len(FILL_IN.findall(text))
    if fills:
        out.append(_warn("fill_in", f"{fills} [FILL IN] spot(s) to complete before publishing"))
    if not d.title.strip():
        out.append(_warn("title", "no title"))
    return out


def has_errors(problems: list[dict]) -> bool:
    return any(p.get("level") == "error" for p in problems)
