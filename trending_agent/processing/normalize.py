"""
trending_agent/processing/normalize.py

Raw item -> Signal, UTC timestamps.

    from trending_agent.processing.normalize import to_utc, clean_text, normalize, from_mapping

    to_utc("Fri, 27 Nov 2026 14:00:00 -0500")   -> 2026-11-27 19:00:00+00:00
    to_utc(1764270000)                          -> epoch seconds (ms also detected)
    clean_text("<p>Hello&nbsp;<b>world</b></p>") -> "Hello world"

    signals = normalize(signals)                # clean every Signal, drop empty ones

    # config-driven JSON APIs (generic_json_api.py):
    from_mapping(item, {"native_id": "$.id", "title": "$.name", "metrics.stars": "$.stargazers_count"},
                 source="github_new", category="developer")
"""
from __future__ import annotations

import html
import math
import re
import time
from collections.abc import Iterable
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from trending_agent.core.models import MAX_TEXT, Category, Signal
from trending_agent.processing.dedupe import canonical_url

# --------------------------------------------------------------- timestamps --

_MIN_YEAR, _MAX_YEAR = 1990, 2100
_ISO_Z = re.compile(r"Z$", re.IGNORECASE)


def _sane(dt: datetime) -> datetime | None:
    return dt if _MIN_YEAR <= dt.year <= _MAX_YEAR else None


def to_utc(value: Any) -> datetime | None:
    """Parse almost any timestamp into an aware UTC datetime (None if unparseable)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return _sane(dt.astimezone(UTC))
    if isinstance(value, date):
        return _sane(datetime(value.year, value.month, value.day, tzinfo=UTC))
    if isinstance(value, time.struct_time):  # feedparser *_parsed fields are UTC
        return _sane(datetime(*value[:6], tzinfo=UTC))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts > 1e14:      # microseconds
            ts /= 1e6
        elif ts > 1e11:    # milliseconds
            ts /= 1e3
        try:
            return _sane(datetime.fromtimestamp(ts, tz=UTC))
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        s = value.strip()
        if re.fullmatch(r"\d{9,16}(\.\d+)?", s):
            return to_utc(float(s))
        try:  # ISO 8601 (2026-11-27, 2026-11-27T14:00:00Z, +05:30 ...)
            return to_utc(datetime.fromisoformat(_ISO_Z.sub("+00:00", s.replace(" UTC", "+00:00"))))
        except ValueError:
            pass
        try:  # RFC 2822 (RSS)
            return to_utc(parsedate_to_datetime(s))
        except (TypeError, ValueError, IndexError):
            pass
        for fmt in ("%Y%m%d%H%M%S", "%Y%m%d", "%d/%m/%Y %H:%M", "%b %d, %Y", "%B %d, %Y"):
            try:
                return to_utc(datetime.strptime(s, fmt))
            except ValueError:
                continue
    return None


# ---------------------------------------------------------------------- text --

_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|br|div|li|h[1-6]|tr|blockquote)[^>]*>", re.IGNORECASE)
_DROP = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_WS = re.compile(r"[ \t\r\f\v \u200b]+")
_NL = re.compile(r"\n{3,}")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: Any, limit: int | None = None) -> str:
    """Strip HTML, decode entities, collapse whitespace."""
    if value is None:
        return ""
    s = str(value)
    if "<" in s and ">" in s:
        s = _DROP.sub(" ", s)
        s = _BLOCK.sub("\n", s)
        s = _TAG.sub(" ", s)
    s = html.unescape(html.unescape(s))  # some feeds double-encode
    s = _CTRL.sub("", s)
    s = "\n".join(_WS.sub(" ", line).strip() for line in s.splitlines())
    s = _NL.sub("\n\n", s).strip()
    if limit and len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0] + "..."
    return s


def clean_title(value: Any) -> str:
    return clean_text(value, limit=300).replace("\n", " ")


def _lang(v: str) -> str:
    v = (v or "").strip().lower().replace("_", "-")
    return v.split("-")[0][:3] if v and v != "und" else "und"


def _region(v: str) -> str:
    v = (v or "").strip()
    return "global" if not v or v.lower() == "global" else v.upper()[:2]


def _metrics(m: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (m or {}).items():
        if isinstance(v, bool) or v is None:
            continue
        try:
            f = float(str(v).replace(",", "")) if isinstance(v, str) else float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):  # drop NaN / inf
            out[str(k).strip().lower()] = f
    return out


# ------------------------------------------------------------------ signals --

def normalize_signal(sig: Signal) -> Signal | None:
    """Return a cleaned copy, or None if nothing usable is left."""
    title = clean_title(sig.title)
    text = clean_text(sig.text, limit=MAX_TEXT)
    url = canonical_url(sig.url) if sig.url else ""
    if not (title or text or url):
        return None
    published = to_utc(sig.published_at)
    if published and published > sig.fetched_at:  # future dates = bad feed clocks
        published = sig.fetched_at
    return sig.model_copy(update={
        "title": title,
        "text": text if text != title else "",
        "url": url,
        "published_at": published,
        "lang": _lang(sig.lang),
        "region": _region(sig.region),
        "metrics": _metrics(sig.metrics),
    })


def normalize(signals: Iterable[Signal]) -> list[Signal]:
    """Normalize a batch; drops empty signals."""
    out = []
    for s in signals:
        n = normalize_signal(s)
        if n is not None:
            out.append(n)
    return out


# ------------------------------------------------- mapping raw dict -> Signal --

_PATH_PART = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def pluck(item: Any, path: str, default: Any = None) -> Any:
    """Tiny JSONPath: '$.a.b[0].c' or 'a.b'. Missing -> default."""
    if not path:
        return default
    p = path[2:] if path.startswith("$.") else path.lstrip("$")
    cur = item
    for key, idx in _PATH_PART.findall(p):
        try:
            cur = cur[int(idx)] if idx else cur[key]
        except (KeyError, IndexError, TypeError):
            return default
    return cur


def from_mapping(item: dict[str, Any], mapping: dict[str, str], source: str,
                 category: Category | str, **defaults: Any) -> Signal | None:
    """Build a Signal from a raw dict using {signal_field: json_path}.
    'metrics.<name>' keys go into metrics. Returns None if nothing usable."""
    fields: dict[str, Any] = dict(defaults)
    metrics: dict[str, Any] = dict(fields.pop("metrics", {}) or {})
    for target, path in mapping.items():
        val = pluck(item, path)
        if val is None:
            continue
        if target.startswith("metrics."):
            metrics[target.split(".", 1)[1]] = val
        else:
            fields[target] = val
    native_id = str(fields.pop("native_id", "") or "")
    url = str(fields.pop("url", "") or "")
    if "published_at" in fields:
        fields["published_at"] = to_utc(fields["published_at"])
    for k in ("title", "text"):
        if k in fields and isinstance(fields[k], (list, tuple)):
            fields[k] = ", ".join(str(x) for x in fields[k] if x is not None and not isinstance(x, (dict, list)))
        elif k in fields and not isinstance(fields[k], str):
            fields[k] = str(fields[k])
    sig = Signal.build(source, category, native_id=native_id or url or str(fields.get("title", "")),
                       url=url, metrics=_metrics(metrics), **fields)
    return normalize_signal(sig)
