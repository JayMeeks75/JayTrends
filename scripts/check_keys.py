"""
scripts/check_keys.py

Test every API key in .env with one small read-only request per service.
Blank keys are skipped. Nothing is posted or sent anywhere.

    python scripts/check_keys.py              # check everything
    python scripts/check_keys.py --phase1     # only keys Phase 1 needs
    python scripts/check_keys.py --only reddit youtube

Exit code 1 if any check FAILs (useful in scripts/CI).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # works even before `pip install -e .`

import httpx
from dotenv import load_dotenv
from rich.table import Table

from trending_agent.core.progress import console, make_progress

load_dotenv(ROOT / ".env")
TIMEOUT = 15


class Skip(Exception):
    """Key not set."""


class Warn(Exception):
    """Reachable but something is off (rate limited, partial access)."""


def env(*names: str) -> list[str]:
    vals = [os.getenv(n, "").strip() for n in names]
    if not all(vals):
        missing = [n for n, v in zip(names, vals, strict=False) if not v]
        raise Skip(f"blank: {', '.join(missing)}")
    return vals


def ua() -> str:
    email = os.getenv("CONTACT_EMAIL", "").strip()
    return f"trending-agent/0.1 ({email})" if email else "trending-agent/0.1"


def ok(r: httpx.Response) -> httpx.Response:
    if r.status_code == 429:
        raise Warn("rate limited (429), key probably fine")
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:100]}")
    return r


# ---------------------------------------------------------------- checks ----
# Each takes an httpx.Client and returns a short detail string.

def contact_email(c):
    (email,) = env("CONTACT_EMAIL")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise RuntimeError("not a valid email address")
    return "format OK"


def github(c):
    (tok,) = env("GITHUB_TOKEN")
    r = ok(c.get("https://api.github.com/rate_limit", headers={"Authorization": f"Bearer {tok}"}))
    core = r.json()["resources"]["core"]
    return f"{core['remaining']}/{core['limit']} calls left this hour"


def youtube(c):
    (key,) = env("YOUTUBE_API_KEY")
    ok(c.get("https://www.googleapis.com/youtube/v3/videos",
             params={"part": "id", "chart": "mostPopular", "maxResults": 1, "key": key}))
    return "mostPopular OK"


def reddit(c):
    cid, secret, agent = env("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT")
    if "your_reddit_username" in agent:
        raise Warn("set your username in REDDIT_USER_AGENT")
    r = ok(c.post("https://www.reddit.com/api/v1/access_token", auth=(cid, secret),
                  data={"grant_type": "client_credentials"}, headers={"User-Agent": agent}))
    if "access_token" not in r.json():
        raise RuntimeError(r.text[:100])
    return "token issued"


def guardian(c):
    (key,) = env("GUARDIAN_API_KEY")
    ok(c.get("https://content.guardianapis.com/search", params={"api-key": key, "page-size": 1}))
    return "search OK"


def nyt(c):
    (key,) = env("NYT_API_KEY")
    r = ok(c.get("https://api.nytimes.com/svc/mostpopular/v2/viewed/1.json", params={"api-key": key}))
    return f"{r.json().get('num_results', 0)} most-viewed articles"


def tmdb(c):
    (key,) = env("TMDB_API_KEY")
    if len(key) > 40:  # v4 read access token
        ok(c.get("https://api.themoviedb.org/3/configuration", headers={"Authorization": f"Bearer {key}"}))
    else:
        ok(c.get("https://api.themoviedb.org/3/configuration", params={"api_key": key}))
    return "configuration OK"


def lastfm(c):
    (key,) = env("LASTFM_API_KEY")
    r = ok(c.get("https://ws.audioscrobbler.com/2.0/",
                 params={"method": "chart.gettopartists", "api_key": key, "format": "json", "limit": 1}))
    if "error" in r.json():
        raise RuntimeError(r.json().get("message", "error"))
    return "top artists OK"


def steam(c):
    (key,) = env("STEAM_API_KEY")
    ok(c.get("https://api.steampowered.com/ISteamWebAPIUtil/GetSupportedAPIList/v1/", params={"key": key}))
    return "key accepted"


def huggingface(c):
    (tok,) = env("HUGGINGFACE_TOKEN")
    r = ok(c.get("https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {tok}"}))
    return f"user {r.json().get('name', '?')}"


def stackexchange(c):
    (key,) = env("STACKEXCHANGE_KEY")
    r = ok(c.get("https://api.stackexchange.com/2.3/info", params={"site": "stackoverflow", "key": key}))
    quota = r.json().get("quota_max", 0)
    if quota <= 300:
        raise RuntimeError("key not applied (quota 300 = anonymous)")
    return f"quota {r.json().get('quota_remaining')}/{quota}"


def producthunt(c):
    (tok,) = env("PRODUCTHUNT_TOKEN")
    r = ok(c.post("https://api.producthunt.com/v2/api/graphql",
                  headers={"Authorization": f"Bearer {tok}"},
                  json={"query": "{ posts(first: 1) { edges { node { id } } } }"}))
    if r.json().get("errors"):
        raise RuntimeError(str(r.json()["errors"])[:100])
    return "posts OK"


def twitch(c):
    cid, secret = env("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET")
    r = ok(c.post("https://id.twitch.tv/oauth2/token",
                  params={"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"}))
    return f"token issued, expires in {r.json().get('expires_in', 0) // 86400} days"


def telegram(c):
    api_id, api_hash = env("TELEGRAM_API_ID", "TELEGRAM_API_HASH")
    if not api_id.isdigit():
        raise RuntimeError("TELEGRAM_API_ID must be a number")
    if not re.fullmatch(r"[0-9a-f]{32}", api_hash):
        raise RuntimeError("TELEGRAM_API_HASH must be 32 hex characters")
    raise Warn("format OK; real login is tested in Week 5")


def naver(c):
    cid, secret = env("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET")
    end = date.today() - timedelta(days=1)
    body = {"startDate": str(end - timedelta(days=7)), "endDate": str(end), "timeUnit": "date",
            "keywordGroups": [{"groupName": "test", "keywords": ["test"]}]}
    ok(c.post("https://openapi.naver.com/v1/datalab/search", json=body,
              headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret}))
    return "DataLab OK"


def ncbi(c):
    (key,) = env("NCBI_API_KEY")
    r = ok(c.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/einfo.fcgi",
                 params={"db": "pubmed", "retmode": "json", "api_key": key}))
    if "error" in r.text[:200].lower():
        raise RuntimeError(r.text[:100])
    return "PubMed OK"


def semantic_scholar(c):
    (key,) = env("SEMANTIC_SCHOLAR_API_KEY")
    ok(c.get("https://api.semanticscholar.org/graph/v1/paper/search",
             params={"query": "test", "limit": 1}, headers={"x-api-key": key}))
    return "search OK"


def coingecko(c):
    (key,) = env("COINGECKO_API_KEY")
    r = c.get("https://api.coingecko.com/api/v3/ping", headers={"x-cg-demo-api-key": key})
    if r.status_code in (400, 401, 403):
        ok(c.get("https://pro-api.coingecko.com/api/v3/ping", headers={"x-cg-pro-api-key": key}))
        return "pro key OK"
    ok(r)
    return "demo key OK"


def coinmarketcap(c):
    (key,) = env("CMC_API_KEY")
    r = ok(c.get("https://pro-api.coinmarketcap.com/v1/key/info", headers={"X-CMC_PRO_API_KEY": key}))
    left = r.json()["data"]["usage"]["current_month"]["credits_left"]
    return f"{left} credits left this month"


def alphavantage(c):
    (key,) = env("ALPHAVANTAGE_API_KEY")
    r = ok(c.get("https://www.alphavantage.co/query",
                 params={"function": "GLOBAL_QUOTE", "symbol": "IBM", "apikey": key}))
    j = r.json()
    if "Error Message" in j:
        raise RuntimeError(j["Error Message"][:100])
    if "Information" in j or "Note" in j:
        raise Warn((j.get("Information") or j.get("Note"))[:80])
    return "quote OK"


def fred(c):
    (key,) = env("FRED_API_KEY")
    ok(c.get("https://api.stlouisfed.org/fred/series",
             params={"series_id": "GDP", "api_key": key, "file_type": "json"}))
    return "series OK"


def data_gov(c):
    (key,) = env("DATA_GOV_API_KEY")
    ok(c.get("https://api.congress.gov/v3/bill", params={"limit": 1, "format": "json", "api_key": key}))
    return "Congress.gov OK"


def adzuna(c):
    app_id, app_key = env("ADZUNA_APP_ID", "ADZUNA_APP_KEY")
    r = ok(c.get("https://api.adzuna.com/v1/api/jobs/us/search/1",
                 params={"app_id": app_id, "app_key": app_key, "results_per_page": 1}))
    return f"{r.json().get('count', 0):,} US jobs indexed"


def usajobs(c):
    (key,) = env("USAJOBS_API_KEY")
    (email,) = env("CONTACT_EMAIL")
    ok(c.get("https://data.usajobs.gov/api/search", params={"Keyword": "analyst", "ResultsPerPage": 1},
             headers={"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key}))
    return "search OK"


def ebay(c):
    cid, secret = env("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET")
    ok(c.post("https://api.ebay.com/identity/v1/oauth2/token", auth=(cid, secret),
              data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"}))
    return "token issued"


def etsy(c):
    key, secret = env("ETSY_API_KEY", "ETSY_SHARED_SECRET")     # since Feb 2026: "keystring:shared_secret"
    ok(c.get("https://api.etsy.com/v3/application/openapi-ping", headers={"x-api-key": f"{key}:{secret}"}))
    return "ping OK"


def ticketmaster(c):
    (key,) = env("TICKETMASTER_API_KEY")
    ok(c.get("https://app.ticketmaster.com/discovery/v2/events.json", params={"size": 1, "apikey": key}))
    return "events OK"


def ollama(c):
    (url,) = env("OLLAMA_URL")
    try:
        r = ok(c.get(f"{url.rstrip('/')}/api/tags", timeout=5))
    except httpx.ConnectError:
        raise RuntimeError("not running - start Ollama") from None
    names = [m["name"] for m in r.json().get("models", [])]
    if not names:
        raise RuntimeError("no models pulled")
    want = os.getenv("OLLAMA_MODEL", "").strip()
    if want and not any(n == want or n.startswith(want + ":") for n in names):
        raise RuntimeError(f"{want} not pulled (have: {', '.join(names[:3])})")
    return want or ", ".join(names[:3])


def discord_webhook(c):
    (url,) = env("DISCORD_WEBHOOK_URL")
    r = ok(c.get(url))  # GET only reads webhook info; sends nothing
    return f"channel webhook '{r.json().get('name', '?')}'"


# name -> (check, needed in Phase 1)
CHECKS: dict[str, tuple[Callable, bool]] = {
    "contact_email": (contact_email, True),
    "github": (github, True),
    "youtube": (youtube, True),
    "reddit": (reddit, True),
    "guardian": (guardian, True),
    "nyt": (nyt, True),
    "ollama": (ollama, False),
    "tmdb": (tmdb, False),
    "lastfm": (lastfm, False),
    "steam": (steam, False),
    "huggingface": (huggingface, False),
    "stackexchange": (stackexchange, False),
    "producthunt": (producthunt, False),
    "twitch": (twitch, False),
    "telegram": (telegram, False),
    "naver": (naver, False),
    "ncbi": (ncbi, False),
    "semantic_scholar": (semantic_scholar, False),
    "coingecko": (coingecko, False),
    "coinmarketcap": (coinmarketcap, False),
    "alphavantage": (alphavantage, False),
    "fred": (fred, False),
    "data_gov": (data_gov, False),
    "adzuna": (adzuna, False),
    "usajobs": (usajobs, False),
    "ebay": (ebay, False),
    "etsy": (etsy, False),
    "ticketmaster": (ticketmaster, False),
    "discord_webhook": (discord_webhook, False),
}

STYLE = {"OK": "green", "FAIL": "red", "WARN": "yellow", "SKIP": "dim"}


def main() -> int:
    ap = argparse.ArgumentParser(description="Test API keys in .env")
    ap.add_argument("--phase1", action="store_true", help="Only keys Phase 1 needs")
    ap.add_argument("--only", nargs="+", metavar="NAME", choices=list(CHECKS), help="Only these checks")
    args = ap.parse_args()

    if not (ROOT / ".env").exists():
        console.print(f"[red]No .env found in {ROOT}[/] - run: Copy-Item .env.example .env")
        return 1

    selected = {n: f for n, (f, p1) in CHECKS.items()
                if (not args.only or n in args.only) and (not args.phase1 or p1)}

    results: list[tuple[str, str, str]] = []
    with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": ua()}, follow_redirects=True) as c, \
            make_progress() as p:
        task = p.add_task("Checking keys", total=len(selected))
        for name, fn in selected.items():
            p.update(task, description=f"Checking {name}")
            try:
                results.append((name, "OK", fn(c)))
            except Skip as e:
                results.append((name, "SKIP", str(e)))
            except Warn as e:
                results.append((name, "WARN", str(e)))
            except httpx.TimeoutException:
                results.append((name, "FAIL", f"timed out after {TIMEOUT}s"))
            except Exception as e:  # noqa: BLE001 - report and keep going
                results.append((name, "FAIL", str(e)[:120]))
            p.advance(task)

    table = Table("Service", "Status", "Detail", title="API key check")
    for name, status, detail in results:
        table.add_row(name, f"[{STYLE[status]}]{status}", detail)
    console.print(table)

    counts = {s: sum(1 for _, st, _ in results if st == s) for s in STYLE}
    console.print("  ".join(f"[{STYLE[s]}]{s} {n}" for s, n in counts.items()))
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
