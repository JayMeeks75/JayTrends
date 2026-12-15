"""
trending_agent/collectors/gdelt.py

GDELT 2.0: GKG (Global Knowledge Graph) + DOC API. Free, no key.

mode: gkg (default)
  Every 15 minutes GDELT publishes a zipped GKG file of news articles worldwide
  with the people, organizations, themes and tone it extracted. This reads
  lastupdate.txt, downloads the newest GKG file once, and turns each article
  into a Signal (text = names + themes, so extraction can count them).

mode: doc
  DOC 2.0 API article search for your own terms (last `timespan`).

    - id: gdelt_gkg
      type: gdelt
      schedule: "every 15m"
      rate_limit: { per_second: 1 }
      params:
        mode: gkg
        max_records: 3000          # articles kept per file
        max_themes: 8

    - id: gdelt_watch
      type: gdelt
      params:
        mode: doc
        queries: ['"artificial intelligence"', 'tariffs']
        timespan: 1h               # 15min, 1h, 24h ...
        max_records: 100           # per query, API max 250
"""
from __future__ import annotations

import csv
import io
import sys
import zipfile
from datetime import UTC, datetime
from typing import Any

import httpx

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

LASTUPDATE = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"
DOC_API = "https://api.gdeltproject.org/api/v2/doc/doc"
STATE_KEY = "gdelt:last_gkg"

# GKG 2.1 column positions
C_ID, C_DATE, C_SRCNAME, C_URL = 0, 1, 3, 4
C_V2THEMES, C_V2LOCATIONS, C_V2PERSONS, C_V2ORGS, C_TONE = 8, 10, 12, 14, 15
C_ALLNAMES, C_EXTRAS = 23, 26

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


# GKG lists these as "organizations" for almost every article (share buttons, footers).
# Override with params.ignore_names in the source config.
DEFAULT_GKG_IGNORE = ("twitter", "facebook", "instagram", "linkedin", "pinterest", "whatsapp",
                      "youtube", "x", "x corp", "threads", "reddit", "flipboard")


def _names(field: str, limit: int = 10) -> list[str]:
    """'Name,offset;Name2,offset' -> unique names in order."""
    seen: dict[str, None] = {}
    for part in (field or "").split(";"):
        name = part.rsplit(",", 1)[0].strip()
        if name and name not in seen:
            seen[name] = None
        if len(seen) >= limit:
            break
    return list(seen)


def _themes(field: str, limit: int) -> list[str]:
    out: dict[str, None] = {}
    for part in (field or "").split(";"):
        theme = part.rsplit(",", 1)[0].strip()
        if theme and not theme.startswith(("TAX_", "WB_", "CRISISLEX_", "UNGP_", "SOC_POINTSOFINTEREST")):
            out[theme] = None
        if len(out) >= limit:
            break
    return list(out)


# GDELT uses FIPS 10-4 country codes; these differ from ISO 3166 (the rest match or are rare)
FIPS_TO_ISO = {
    "UK": "GB", "GM": "DE", "JA": "JP", "CH": "CN", "SF": "ZA", "AS": "AU", "RS": "RU", "KS": "KR",
    "KN": "KP", "SP": "ES", "EI": "IE", "SZ": "CH", "PO": "PT", "SW": "SE", "IS": "IL", "TU": "TR",
    "NI": "NG", "UP": "UA", "BM": "MM", "VM": "VN", "RP": "PH", "EZ": "CZ", "LO": "SK", "AU": "AT",
    "DA": "DK", "BU": "BG", "TW": "TW", "SN": "SG", "IZ": "IQ", "LE": "LB", "BG": "BD", "CE": "LK",
    "SA": "SA", "AE": "AE", "CI": "CL", "AR": "AR", "UY": "UY", "PA": "PY", "PM": "PA",
}


def _country(field: str) -> str:
    """First location's country (FIPS -> ISO) from V2Locations."""
    first = (field or "").split(";")[0].split("#")
    if len(first) > 2 and len(first[2]) == 2:
        return FIPS_TO_ISO.get(first[2], first[2])
    return "global"


def _title(extras: str) -> str:
    start = (extras or "").find("<PAGE_TITLE>")
    if start < 0:
        return ""
    end = extras.find("</PAGE_TITLE>", start)
    return extras[start + 12:end if end > 0 else None].strip()


def _ts(s: str) -> datetime | None:
    try:
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except (ValueError, TypeError):
        return None


@register("gdelt")
class GDELTCollector(BaseCollector):
    state = None  # tests can inject a StateStore

    def _state(self):
        if self.state is None:
            from trending_agent.storage.db import get_state
            type(self).state = get_state()
        return self.state

    def fetch(self) -> list[Signal]:
        mode = self.params.get("mode", "gkg")
        if mode == "gkg":
            return self._gkg()
        if mode == "doc":
            return self._doc()
        raise ValueError("params.mode must be 'gkg' or 'doc'")

    # ------------------------------------------------------------------ GKG
    def latest_gkg_url(self) -> str:
        text = self.get(LASTUPDATE).text
        for line in text.splitlines():
            parts = line.split()
            if parts and parts[-1].endswith(".gkg.csv.zip"):
                return parts[-1]
        raise RuntimeError("no GKG file listed in lastupdate.txt")

    def _gkg(self) -> list[Signal]:
        url = self.latest_gkg_url()
        state = self._state()
        state_key = f"{STATE_KEY}:{self.cfg.id}"
        if state.get(state_key) == url:
            self.log.debug("GKG file unchanged: %s", url)
            return []
        try:
            data = self.get(url, timeout=120).content
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:  # listed but not uploaded yet; next run picks it up
                self.log.info("GKG file not available yet: %s", url)
                return []
            raise
        signals = list(self.parse_gkg(data))
        state.set(state_key, url)
        return signals

    def parse_gkg(self, zip_bytes: bytes) -> list[Signal]:
        max_records = int(self.params.get("max_records", 3000))
        max_themes = int(self.params.get("max_themes", 8))
        out: list[Signal] = []
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            name = zf.namelist()[0]
            with zf.open(name) as raw:
                reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"),
                                    delimiter="\t", quoting=csv.QUOTE_NONE)
                for row in reader:
                    if len(row) < 16 or not row[C_URL].startswith("http"):
                        continue
                    sig = self._gkg_row(row, max_themes)
                    if sig:
                        out.append(sig)
                    if len(out) >= max_records:
                        break
        return out

    def _boilerplate(self) -> set[str]:
        """Names GDELT pulls from share buttons and 'follow us' footers on nearly every article."""
        if not hasattr(self, "_skip_names"):
            names = self.params.get("ignore_names", DEFAULT_GKG_IGNORE)
            self._skip_names = {str(n).strip().lower() for n in names or []}
        return self._skip_names

    def _gkg_row(self, row: list[str], max_themes: int) -> Signal | None:
        skip = self._boilerplate()
        persons = [n for n in _names(row[C_V2PERSONS]) if n.lower() not in skip]
        orgs = [n for n in _names(row[C_V2ORGS]) if n.lower() not in skip]
        names = [n for n in (_names(row[C_ALLNAMES], 15) if len(row) > C_ALLNAMES else [])
                 if n.lower() not in skip]
        themes = _themes(row[C_V2THEMES], max_themes)
        if not (persons or orgs or names):
            return None
        tone = (row[C_TONE] or "").split(",")
        metrics: dict[str, Any] = {}
        if tone and tone[0]:
            try:
                metrics = {"tone": float(tone[0]), "polarity": float(tone[3]) if len(tone) > 3 else 0.0}
            except ValueError:
                pass
        lines = []
        if persons:
            lines.append("People: " + "; ".join(persons))
        if orgs:
            lines.append("Organizations: " + "; ".join(orgs))
        extra = [n for n in names if n not in persons and n not in orgs]
        if extra:
            lines.append("Names: " + "; ".join(extra))
        if themes:
            lines.append("Themes: " + ", ".join(t.lower().replace("_", " ") for t in themes))
        title = _title(row[C_EXTRAS]) if len(row) > C_EXTRAS else ""
        return self.signal(
            native_id=row[C_ID],
            url=row[C_URL],
            title=title or row[C_SRCNAME],
            text="\n".join(lines),
            published_at=_ts(row[C_DATE]),
            region=_country(row[C_V2LOCATIONS]),
            lang="en",
            metrics=metrics,
        )

    # ------------------------------------------------------------------ DOC
    def _doc(self) -> list[Signal]:
        p = self.params
        queries = p.get("queries") or []
        if not queries:
            raise ValueError("doc mode needs params.queries")
        out: list[Signal] = []
        for q in queries:
            data = self.get_json(DOC_API, params={
                "query": q, "mode": "artlist", "format": "json", "sort": "datedesc",
                "maxrecords": min(250, int(p.get("max_records", 100))),
                "timespan": p.get("timespan", "1h"),
            })
            for a in (data or {}).get("articles", []):
                out.append(self.signal(
                    native_id=a.get("url", ""),
                    url=a.get("url", ""),
                    title=a.get("title", ""),
                    text=f"Query: {q}",
                    published_at=_ts(a.get("seendate", "").replace("T", "").replace("Z", "")),
                    lang=(a.get("language") or "und")[:2].lower(),
                    region="global",  # DOC API gives country names, not codes
                ))
        return out
