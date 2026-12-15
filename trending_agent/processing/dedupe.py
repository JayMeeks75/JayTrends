"""
trending_agent/processing/dedupe.py

URL canonicalization + SimHash.

    from trending_agent.processing.dedupe import canonical_url, simhash, Deduper

    canonical_url("https://www.Site.com/a/?utm_source=x&b=2#top")  -> "https://site.com/a?b=2"

    d = Deduper()
    d.preload(db.recent_fingerprints(days=3))   # optional: history from the DB
    unique, dropped = d.filter(signals)

A signal is a duplicate when:
  1. its id was already seen (same source + native id), or
  2. its canonical URL was already seen (same story via another feed), or
  3. its title+text SimHash is within `max_distance` bits of one already seen
     (reworded syndicated copy). Only checked for texts with >= `min_tokens` words.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from trending_agent.core.models import Signal

# ------------------------------------------------------------------- URLs ---

TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "twclid", "ttclid",
    "igshid", "mc_cid", "mc_eid", "mkt_tok", "_hsenc", "_hsmi", "hsctatracking",
    "ref", "ref_src", "ref_url", "referrer", "src", "source", "cmpid", "cmp", "share",
    "spm", "si", "s", "smid", "smtyp", "ito", "itm_source", "itm_medium", "itm_campaign",
    "ncid", "sr_share", "ocid", "guccounter", "guce_referrer", "guce_referrer_sig",
    "amp", "output", "partner", "rss", "feature",
}
TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "at_", "oly_", "vero_", "__")
KEEP_ALWAYS = {"v", "id", "p", "q", "list", "t", "story_fbid", "article", "page"}
STRIP_HOST_PREFIXES = ("www.", "m.", "mobile.", "amp.")
DEFAULT_PORTS = {"http": "80", "https": "443"}


def canonical_url(url: str) -> str:
    """Normalize a URL so the same page from different links compares equal."""
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme not in ("http", "https"):
        return url

    scheme = "https"  # treat http/https as the same page
    host = (parts.hostname or "").lower().rstrip(".")
    for prefix in STRIP_HOST_PREFIXES:
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix):]
            break
    port = parts.port
    netloc = host if port is None or str(port) == DEFAULT_PORTS.get(parts.scheme) else f"{host}:{port}"

    path = re.sub(r"/{2,}", "/", parts.path or "/")
    path = re.sub(r"/(amp|index\.html?|index\.php)/?$", "/", path, flags=re.IGNORECASE)
    if len(path) > 1:
        path = path.rstrip("/")

    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() in KEEP_ALWAYS
        or (k.lower() not in TRACKING_PARAMS and not k.lower().startswith(TRACKING_PREFIXES))
    ]
    query.sort()
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


# ---------------------------------------------------------------- SimHash ---

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
BITS = 64
MASK = (1 << BITS) - 1


def tokens(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text or "")]


def _h64(s: str) -> int:
    return int.from_bytes(hashlib.blake2b(s.encode("utf-8"), digest_size=8).digest(), "big")


def simhash(text: str, shingle: int = 3) -> int:
    """64-bit SimHash of word shingles. Similar texts -> few differing bits."""
    words = tokens(text)
    if not words:
        return 0
    feats = [" ".join(words[i:i + shingle]) for i in range(max(1, len(words) - shingle + 1))]
    v = [0] * BITS
    for f in feats:
        h = _h64(f)
        for i in range(BITS):
            v[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(BITS):
        if v[i] > 0:
            out |= 1 << i
    return out & MASK


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def signal_text(sig: Signal) -> str:
    return f"{sig.title} {sig.text}".strip()


# ---------------------------------------------------------------- Deduper ---

class Deduper:
    """Tracks ids, canonical URLs and SimHashes; drops repeats."""

    BANDS = 4                      # 4 x 16-bit bands: finds matches within <= 3 bits
    BAND_BITS = BITS // BANDS

    def __init__(self, max_distance: int = 3, min_tokens: int = 8) -> None:
        if max_distance >= self.BANDS:
            raise ValueError(f"max_distance must be < {self.BANDS} with {self.BANDS} bands")
        self.max_distance = max_distance
        self.min_tokens = min_tokens
        self.ids: set[str] = set()
        self.urls: set[str] = set()
        self._bands: list[dict[int, list[int]]] = [{} for _ in range(self.BANDS)]
        self.stats = {"id": 0, "url": 0, "near": 0}

    def _band_keys(self, h: int) -> list[int]:
        m = (1 << self.BAND_BITS) - 1
        return [(h >> (i * self.BAND_BITS)) & m for i in range(self.BANDS)]

    def _add_hash(self, h: int) -> None:
        for i, k in enumerate(self._band_keys(h)):
            self._bands[i].setdefault(k, []).append(h)

    def near_duplicate(self, h: int) -> bool:
        if not h:
            return False
        for i, k in enumerate(self._band_keys(h)):
            for other in self._bands[i].get(k, ()):
                if hamming(h, other) <= self.max_distance:
                    return True
        return False

    def preload(self, rows: Iterable[tuple[str, str | None, int | None]]) -> int:
        """Seed with (id, canonical_url, simhash) rows from history."""
        n = 0
        for sid, url, h in rows:
            self.ids.add(sid)
            if url:
                self.urls.add(url)
            if h:
                self._add_hash(int(h))
            n += 1
        return n

    def check(self, sig: Signal, id_only: bool = False) -> str | None:
        """Reason it's a duplicate ('id' | 'url' | 'near'), or None if new. Records it if new.

        id_only: only the id counts (for daily snapshot sources, where the same URL legitimately
        comes back every day).
        """
        if sig.id in self.ids:
            return "id"
        if id_only:
            self.ids.add(sig.id)
            return None
        url = canonical_url(sig.url)
        if url and url in self.urls:
            return "url"
        text = signal_text(sig)
        h = simhash(text) if len(tokens(text)) >= self.min_tokens else 0
        if h and self.near_duplicate(h):
            return "near"
        self.ids.add(sig.id)
        if url:
            self.urls.add(url)
        if h:
            self._add_hash(h)
        return None

    def filter(self, signals: Iterable[Signal], id_only: bool = False) -> tuple[list[Signal], int]:
        """Return (unique signals, number dropped)."""
        unique, dropped = [], 0
        for s in signals:
            reason = self.check(s, id_only)
            if reason:
                self.stats[reason] += 1
                dropped += 1
            else:
                unique.append(s)
        return unique, dropped
