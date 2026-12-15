"""
trending_agent/processing/geo.py

Region tagging: items from "global" sources (world news, Hacker News, Bluesky ...) get
a country code when their title clearly names one country, so trends can be filtered
by region (report, API: /trends?region=US).

    from trending_agent.processing.geo import countries_in, tag_regions
    countries_in("Tokyo stocks rally as yen weakens")      -> ["JP"]
    signals = tag_regions(signals)                         # only touches region == "global"

Rules:
  - Only the title (plus the first 200 characters of text when there's no title) is read.
  - Exactly one country must be named; two or more ("US-China talks") stay "global".
  - Countries, demonyms ("German"), capitals and big cities, and US states (-> US).
  - Words that are also common English words or names (e.g. "Georgia", "Jordan",
    "Chad", "Turkey") are not matched on their own.
Extend with settings.yaml -> geo.extra: { "Some Place": "XX" }.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Signal

log = get_logger(__name__)

# code: names (lowercase). Kept compact on purpose: precision matters more than recall.
GAZETTEER: dict[str, list[str]] = {
    "US": ["united states", "us", "u.s.", "usa", "american", "americans", "washington dc", "white house", "pentagon",
           "new york", "los angeles", "chicago", "houston", "san francisco", "silicon valley", "seattle", "boston",
           "miami", "atlanta", "dallas", "philadelphia", "phoenix", "denver", "detroit", "las vegas",
           "california", "texas", "florida", "ohio", "michigan", "pennsylvania", "illinois", "arizona",
           "maryland", "delaware", "virginia", "massachusetts", "new jersey", "north carolina", "tennessee",
           "colorado", "oregon", "minnesota", "wisconsin", "missouri", "louisiana", "kentucky", "alabama",
           "oklahoma", "utah", "nevada", "iowa", "kansas", "arkansas", "mississippi", "nebraska", "idaho",
           "hawaii", "alaska", "new mexico", "south carolina", "connecticut", "rhode island", "vermont",
           "new hampshire", "maine", "montana", "wyoming", "north dakota", "south dakota", "west virginia"],
    "GB": ["united kingdom", "uk", "u.k.", "britain", "british", "england", "english channel", "scotland",
           "scottish", "wales", "welsh", "northern ireland", "london", "manchester", "birmingham", "liverpool",
           "edinburgh", "glasgow", "downing street", "westminster"],
    "CA": ["canada", "canadian", "canadians", "ottawa", "toronto", "montreal", "vancouver", "calgary", "quebec",
           "ontario", "alberta", "british columbia"],
    "AU": ["australia", "australian", "australians", "canberra", "sydney", "melbourne", "brisbane", "perth",
           "new south wales", "queensland", "tasmania"],
    "NZ": ["new zealand", "auckland", "wellington"],
    "IE": ["ireland", "irish", "dublin"],
    "IN": ["india", "indian", "indians", "new delhi", "delhi", "mumbai", "bengaluru", "bangalore", "chennai",
           "kolkata", "hyderabad", "modi"],
    "CN": ["china", "chinese", "beijing", "shanghai", "shenzhen", "guangzhou", "xi jinping"],
    "HK": ["hong kong"],
    "TW": ["taiwan", "taiwanese", "taipei"],
    "JP": ["japan", "japanese", "tokyo", "osaka", "kyoto"],
    "KR": ["south korea", "korean", "seoul", "busan"],
    "KP": ["north korea", "pyongyang"],
    "SG": ["singapore", "singaporean"],
    "ID": ["indonesia", "indonesian", "jakarta"],
    "PH": ["philippines", "philippine", "filipino", "manila"],
    "VN": ["vietnam", "vietnamese", "hanoi", "ho chi minh"],
    "TH": ["thailand", "thai", "bangkok"],
    "MY": ["malaysia", "malaysian", "kuala lumpur"],
    "PK": ["pakistan", "pakistani", "islamabad", "karachi", "lahore"],
    "BD": ["bangladesh", "bangladeshi", "dhaka"],
    "DE": ["germany", "german", "germans", "berlin", "munich", "frankfurt", "hamburg", "bundestag"],
    "FR": ["france", "french", "paris", "marseille", "lyon", "macron", "elysee"],
    "ES": ["spain", "spanish", "madrid", "barcelona"],
    "IT": ["italy", "italian", "italians", "rome", "milan", "naples", "venice"],
    "PT": ["portugal", "portuguese", "lisbon"],
    "NL": ["netherlands", "dutch", "amsterdam", "rotterdam", "the hague"],
    "BE": ["belgium", "belgian", "brussels"],
    "CH": ["switzerland", "swiss", "zurich", "geneva", "bern"],
    "AT": ["austria", "austrian", "vienna"],
    "SE": ["sweden", "swedish", "stockholm"],
    "NO": ["norway", "norwegian", "oslo"],
    "DK": ["denmark", "danish", "copenhagen"],
    "FI": ["finland", "finnish", "helsinki"],
    "PL": ["poland", "polish", "warsaw", "krakow"],
    "CZ": ["czech republic", "czechia", "czech", "prague"],
    "HU": ["hungary", "hungarian", "budapest"],
    "RO": ["romania", "romanian", "bucharest"],
    "GR": ["greece", "greek", "athens"],
    "UA": ["ukraine", "ukrainian", "ukrainians", "kyiv", "kiev", "zelensky", "zelenskyy", "kharkiv", "odesa"],
    "RU": ["russia", "russian", "russians", "moscow", "kremlin", "putin", "st petersburg"],
    "TR": ["turkish", "ankara", "istanbul", "erdogan", "turkiye", "türkiye"],
    "IL": ["israel", "israeli", "israelis", "tel aviv", "jerusalem", "netanyahu"],
    "PS": ["gaza", "palestinian", "palestinians", "west bank", "hamas"],
    "LB": ["lebanon", "lebanese", "beirut", "hezbollah"],
    "SY": ["syria", "syrian", "damascus"],
    "IQ": ["iraq", "iraqi", "baghdad"],
    "IR": ["iran", "iranian", "tehran"],
    "SA": ["saudi arabia", "saudi", "riyadh"],
    "AE": ["united arab emirates", "uae", "dubai", "abu dhabi", "emirati"],
    "QA": ["qatar", "qatari", "doha"],
    "EG": ["egypt", "egyptian", "cairo"],
    "NG": ["nigeria", "nigerian", "lagos", "abuja"],
    "KE": ["kenya", "kenyan", "nairobi"],
    "ZA": ["south africa", "south african", "johannesburg", "cape town", "pretoria"],
    "ET": ["ethiopia", "ethiopian", "addis ababa"],
    "SD": ["sudan", "sudanese", "khartoum"],
    "MX": ["mexico", "mexican", "mexicans", "mexico city", "guadalajara", "monterrey"],
    "BR": ["brazil", "brazilian", "brasilia", "sao paulo", "são paulo", "rio de janeiro", "lula"],
    "AR": ["argentina", "argentine", "argentinian", "buenos aires", "milei"],
    "CL": ["chile", "chilean", "santiago"],
    "CO": ["colombia", "colombian", "bogota", "bogotá"],
    "PE": ["peru", "peruvian", "lima"],
    "VE": ["venezuela", "venezuelan", "caracas", "maduro"],
    "CU": ["cuba", "cuban", "havana"],
}

# Ambiguous on their own (common words / names): only matched as part of a longer name above.
STOP = {"georgia", "jordan", "chad", "turkey", "china clay", "guinea", "niger", "mali", "india pale ale"}


@lru_cache(maxsize=1)
def _pattern() -> tuple[re.Pattern, dict[str, str]]:
    from trending_agent.core.config import get_settings
    lookup: dict[str, str] = {}
    for code, names in GAZETTEER.items():
        for n in names:
            lookup[n] = code
    try:
        extra = (getattr(get_settings(), "geo", None) or {}).get("extra") or {}
    except Exception:
        log.debug("geo.extra unreadable", exc_info=True)
        extra = {}
    for name, code in extra.items():
        lookup[str(name).lower()] = str(code).upper()
    names = sorted(lookup, key=len, reverse=True)           # longest first: "new south wales" before "wales"
    pat = re.compile(r"(?<![\w.])(" + "|".join(re.escape(n) for n in names) + r")(?![\w])", re.IGNORECASE)
    return pat, lookup


def countries_in(text: str) -> list[str]:
    """Distinct country codes named in the text, in order of first mention."""
    pat, lookup = _pattern()
    seen: list[str] = []
    for m in pat.finditer(text or ""):
        word = m.group(1).lower()
        if word in STOP:
            continue
        # "US" must be upper-case to mean the country (avoids "us" the pronoun)
        if word in ("us", "uk", "uae") and m.group(1) != m.group(1).upper():
            continue
        code = lookup[word]
        if code not in seen:
            seen.append(code)
    return seen


def region_for(sig: Signal) -> str | None:
    text = sig.title or (sig.text or "")[:200]
    found = countries_in(text)
    return found[0] if len(found) == 1 else None


def tag_regions(signals: Iterable[Signal]) -> list[Signal]:
    """Fill region for 'global' signals that clearly name one country."""
    out = []
    for s in signals:
        if s.region == "global":
            code = region_for(s)
            if code:
                s = s.model_copy(update={"region": code})
        out.append(s)
    return out
