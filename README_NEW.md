# Uncle Jay Knows

*Also called **JayTrend**. Formerly TrendingAgent / TrenD-BoT. The command is still `trend` and the code folder is still `trending_agent`.*

> **About this file.** A refreshed copy of the earlier README, checked against the code and folder on 2026-12-14.
> Changes: the current project path, a short quick start at the top, the `trend content` commands added to the Commands
> section, an updated project layout, and a new section at the end (**Known gaps**). Where this file and the code disagree, the code wins.
> I read the code and the docs. I did not run the program, and I did not open `.env`.

## Quick start in 8 lines

```powershell
cd "G:\WORKING-PROJECTS\Uncle_Jay_Knows_v0.3.1"
python -m venv .venv ; .venv\Scripts\Activate.ps1     # Python 3.12 or newer
pip install -e ".[dev,sources]"
python -m spacy download en_core_web_sm
# put your keys in .env  (NAME=value, one per line; see "API keys" below)
trend validate          # pings every source once (~2 min)
trend coldstart         # backfill history + detect + report (20-60 min, first time only)
trend run --serve       # leave running; dashboard at http://127.0.0.1:8000
```

Python 3.12+ is required. `first_run.ps1` does most of this for you (see the next section).

Finds topics that are gaining attention **faster than normal** across ~60 free public
sources (news, search, social, developer, charts, research, finance, government, jobs,
events), confirms them in more than one kind of source, groups related terms into one
story, scores them 0–100, explains them in a sentence, and delivers a daily report
(markdown + HTML), alerts and a local API.

The goal of Phase 1–2 is to run it at **$0 for 4–6 weeks**, review the results every day,
and use that record to decide whether paid data sources are worth buying
(see [Decision gate](#decision-gate)).

---

## New in v0.3.1 (December 2, 2026)

**First run on Windows, in order** (PowerShell, from anywhere):

```powershell
. "G:\WORKING-PROJECTS\Uncle_Jay_Knows_v0.3.1\first_run.ps1"            # venv, requirements, spaCy model, .env -> menu: [1] Guided setup
& ".\setup_ollama_alerts.ps1"   # NOT IN THIS FOLDER right now (see Known gaps); set up Ollama by hand instead
trend validate                                     # ping every source once (~2 min)
trend coldstart                                    # backfill history + detect + report (20-60 min)
trend run --serve                                  # leave running; dashboard at http://127.0.0.1:8000
```

| What | Why it matters | Try it |
|---|---|---|
| **New name: Uncle Jay Knows** | Shown in the dashboard, reports, alerts and docs. The command (`trend`) and code folder (`trending_agent`) are unchanged, so nothing breaks. | — |
| **`first_run.ps1`** | One script for a fresh PC: checks Python 3.12+, finds or creates the venv, installs requirements only when `pyproject.toml` changes, gets the spaCy model, and fixes the Notepad trap (a `.env` saved as `.env.txt`). Menu: guided setup, step-by-step commands, key check, tests. | `. .\first_run.ps1` |
| **`setup_ollama_alerts.ps1`** | Installs and starts Ollama if needed, downloads the model in `.env`, checks it answers, then sends a test to every alert channel. | `& .\setup_ollama_alerts.ps1` |
| **Commands work while it runs** | With `trend run --serve` running, `trend report`, `brief`, `stats`, `detect`, `review`, `content make`, `backup` … run inside it instead of stopping at *Database busy*. | any `trend` command |
| **3 new sources** | `polymarket_events` (prediction-market volume, no key), `alphavantage_most_active` (most-traded US stocks, `ALPHAVANTAGE_API_KEY`), `producthunt_today` (top launches, `PRODUCTHUNT_TOKEN`). Both keys were already in `.env.example`. | `trend validate -s polymarket_events` |
| **Backups work on Windows** | The backup now copies the database through DuckDB, which also works while it is open (Windows locks the file). | `trend backup` |
| **Dashboard protection** | Other websites can't send requests to your local dashboard through your browser (cross-site and DNS-rebinding checks). Scripts and `curl` on your PC still work. | — |
| **Safer `.gitignore`** | Now covers `venv/`, `.env.txt`, `.env.bak`, `*.bak` and `data/backups/`. | — |
| **Cleaner code** | Linter warnings 473 → 11; a `[tool.ruff]` section in `pyproject.toml`. 248 tests. | `ruff check .` / `pytest -q` |

**Keys:** the program only reads `.env`. If Windows hides file extensions, a file that looks like `.env`
may really be `.env.txt`. Turn on File Explorer > View > Show > File name extensions, or let
`first_run.ps1` fix it.

---

## New in v0.2

| What | Why it matters | Try it |
|---|---|---|
| **Day-one detection** | New sources no longer wait 7 days. Terms are judged against a *borrowed* baseline (their share of mentions on mature sources of the same kind, plus general word frequency) and shown with a ◌ / "day-one" badge until real history exists. | `trend detect` |
| **Backfill for 10+ more sources** | arXiv, OpenAlex, PubMed, bioRxiv, medRxiv, Federal Register, openFDA, Guardian (and any JSON source with a `backfill:` block) now load past days, so more categories have real baselines. | `trend backfill` |
| **One-command start** | Full backfill (GDELT included) → detect → report. | `trend coldstart` |
| **Forecast per trend** | Outlook (accelerating / growing / plateau / cooling), expected 7-day change, next 3 days, 6-hour momentum, confidence. | report "Outlook" column |
| **Spread path + early leads** | The order in which source kinds picked a trend up ("developer → news"). Trends that start outside news and then reach it are flagged as early leads. | dashboard |
| **Breaking now** | Terms whose share of each source jumped in the last 6 hours — earlier than full trends. | report / dashboard |
| **Analyst briefing** | For the top 10: what, why now, drivers, angle (how to use it), watch next, risk, confidence + a headline and summary for the day. Local LLM if Ollama runs, rules otherwise. | `trend brief` |
| **Interactive dashboard** | Trend list with filters, 30-day chart + forecast, 48-hour chart, evidence, analyst note, term lookup, keyboard review (j/k, y/n). | `trend dashboard` |
| **Review in one click** | Real? / Seen elsewhere first? / Acted on? buttons save to the database, mirror into `docs/REVIEW_LOG.md`, and compute the **decision gate live**. | `trend review` |

Upgrading from v0.1: extract over the project folder (your `data/`, `.env` and edited configs are
not in the update), then `pip install -e ".[dev,sources]"` (adds `wordfreq`). The database
upgrades itself on first run (migration `002_v2_intelligence.sql`). Then run `trend coldstart`
(or `trend backfill`) once.

---

## Contents

0. [New in v0.3.1](#new-in-v031-december-2-2026) · [New in v0.2](#new-in-v02)
1. [How it works](#how-it-works)
2. [Build status](#build-status)
3. [Requirements](#requirements)
4. [Install](#install)
5. [API keys](#api-keys)
6. [Quick start](#quick-start)
7. [Commands](#commands)
8. [Sources](#sources)
9. [Features in detail](#features-in-detail)
10. [Configuration files](#configuration-files)
11. [Data folder](#data-folder)
12. [Daily routine and decision gate](#daily-routine-and-decision-gate)
13. [Troubleshooting](#troubleshooting)
14. [FAQ](#faq)
15. [Project layout](#project-layout)
16. [Development and tests](#development-and-tests)

---

## How it works

```
Sources ─► Collect ─► Raw copy ─► Clean ─► Language ─► Region ─► Spam filter ─► De-duplicate ─► Database
                                                                                                  │
Report / Alerts / API ◄─ Summaries ◄─ Group related ◄─ Score ◄─ Lifecycle ◄─ Confirm ◄─ Spike test ◄─ Term counts ◄─ Extract terms
```

1. **Collect.** Each source returns *signals*: one article, post, search query,
   repo, video, paper, filing or chart entry.
2. **Clean and filter.** Text is tidied, the language is detected, items from global
   sources get a country when their title names one, and spam and repeats are removed.
3. **Extract terms.** People, companies, products, places, keywords and hashtags are
   pulled from each signal and merged into one spelling ("US", "USA" and
   "United States" become one term).
4. **Count.** Every term gets hourly and daily counts per source.
5. **Detect.** A term is a candidate when today's count is far above its own
   normal level (robust z-score ≥ 3). Brand-new terms qualify if 3+ sources
   mention them within 24 hours.
6. **Confirm.** It must also be rising in **2 or more source categories** (for
   example news *and* social). One noisy feed can't create a trend.
7. **Score and rank.** Each trend gets a 0–100 score and a life stage (emerging,
   rising, peaking or fading).
8. **Group.** Terms that are the same story ("Air Force", "Cloud One") are folded
   into one entry.
9. **Explain.** Each trend gets one sentence (from a local LLM if Ollama is running,
   otherwise from its most representative headline) and its best evidence links.
10. **Deliver.** Daily markdown + HTML report, alerts (Discord, Slack, email, phone),
    a local API, and CSV/JSON exports.

---

## Build status

Everything in the plan is built: 61 configured sources (53 enabled, the rest need a
key or are scrape sources left off on purpose), detection, scoring, clustering, LLM
summaries, reports, alerts, API, retention and export. v0.2 adds day-one detection, forecasts,
an analyst briefing, the dashboard and the live decision gate. The test count has grown since (248 tests at v0.3.1, per the CHANGELOG).

| Part | Where |
|---|---|
| Collectors: RSS, JSON APIs, CSV, scrape (off), GDELT, Wikipedia, Hacker News, GitHub, Reddit, Google Trends, Bluesky, YouTube, Mastodon, Twitch, Telegram, Steam, Apple charts, package registries, Hugging Face, crypto, SEC EDGAR, academic, government | `trending_agent/collectors/` |
| Cleaning, region tagging, spam filter, de-duplication, term extraction, sentiment (optional) | `processing/`, `extraction/` |
| Detection, confirmation, scoring, lifecycle | `detection/`, `scoring/` |
| Grouping related trends, summaries, evidence | `clustering/`, `intelligence/` |
| Backfill, scheduler | `core/` |
| Reports (md + HTML), alerts, API, export | `output/` |
| Source health, metrics, validation, retention | `monitoring/`, `storage/retention.py` |

---

## Requirements

- Windows 10/11, macOS or Linux
- Python **3.12** or newer
- About 2 GB free disk for the first months (see [FAQ](#faq))
- Internet connection. No paid services are required.

---

## Install

Run these in a terminal in the project folder (`G:\WORKING-PROJECTS\Uncle_Jay_Knows_v0.3.1`).

```powershell
# 1. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1            # macOS/Linux: source .venv/bin/activate

# 2. Install the project with its test and extra-source packages
pip install -e ".[dev,sources]"

# 3. Download the English language model used for names and places
python -m spacy download en_core_web_sm      

# 4. Create your keys file
copy .env.example .env                # macOS/Linux: cp .env.example .env

# 5. Check everything
pytest                                # expect: all passed
trend version
trend sources
```

Activate the environment (`.venv\Scripts\Activate.ps1`) every time you open a new
terminal. The prompt then starts with `(.venv)`.

**After extracting an update zip**, run `pip install -e ".[dev,sources]"` again
whenever the update includes `pyproject.toml`.

Optional extras:

| Extra | Adds | For |
|---|---|---|
| `dev` | pytest, ruff, FastAPI, uvicorn | tests, and the API |
| `sources` | beautifulsoup4, vaderSentiment, telethon | scrape sources, better sentiment, Telegram |
| `ml` | sentence-transformers, scikit-learn | better grouping of related trends (meaning, not just words); HDBSCAN |
| `api` | FastAPI, uvicorn | `trend serve` without the dev extra |
| `all` | everything | |

**Optional: local LLM for summaries.** Install Ollama from ollama.com, then run
`ollama pull llama3.1:8b`. With it running, every trend gets a written one-line
explanation; without it, a plain summary from the best headline is used. Any
OpenAI-compatible server works too (see `.env.example`).

---

## API keys

Keys go in `.env` in the project folder, one per line: `NAME=value`, with no quotes
and no spaces around `=`. `.env` is ignored by git, so never commit or share it.

Test your keys with:

```powershell
python scripts/check_keys.py            # every key that is filled in
python scripts/check_keys.py --phase1   # only the ones Phase 1 uses
python scripts/check_keys.py --only github youtube
```

### Keys

Most sources need **no key**. The ones below are all free.

| Key | Used by | Where to get it |
|---|---|---|
| `CONTACT_EMAIL` | Wikipedia, SEC, OpenAlex, NWS (polite User-Agent for all) | Your email. **Required for Wikipedia**, which returns 403 without it. |
| `GITHUB_TOKEN` | `github_new_repos` | github.com → Settings → Developer settings → Personal access tokens → Tokens (classic) → Generate. **No scopes needed.** |
| `GUARDIAN_API_KEY` | `guardian_latest` | open-platform.theguardian.com/access → Register for a developer key (emailed). |
| `NYT_API_KEY` | `nyt_most_viewed` | developer.nytimes.com → Apps → New App → enable **Most Popular API** → copy the **Key**, not the App ID. |
| `YOUTUBE_API_KEY` | `youtube_popular` | console.cloud.google.com → new project → enable **YouTube Data API v3** → Credentials → Create API key. |
| `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT` | `reddit_*` | reddit.com/prefs/apps (script app). **Needs approval** first; see [Troubleshooting](#reddit). |
| `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` | `twitch_top` | dev.twitch.tv/console/apps → Register (Confidential) |
| `TMDB_API_KEY` | `tmdb_trending` | themoviedb.org → Settings → API |
| `LASTFM_API_KEY` | `lastfm_top_tracks` | last.fm/api/account/create |
| `CMC_API_KEY` | `cmc_movers` | coinmarketcap.com/api (Basic, free) |
| `FRED_API_KEY` | `fred_releases` | fred.stlouisfed.org → My Account → API Keys |
| `DATA_GOV_API_KEY` | `congress_bills` (and higher openFDA limits) | api.data.gov/signup |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | `adzuna_watch` | developer.adzuna.com |
| `USAJOBS_API_KEY`, `USAJOBS_EMAIL` | `usajobs_new` | developer.usajobs.gov |
| `TICKETMASTER_API_KEY` | `ticketmaster_new` | developer.ticketmaster.com |
| `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | `telegram_channels` (off) | my.telegram.org → API development tools; then a one-time login (see [Sources](#sources)) |
| `STACKEXCHANGE_KEY` (optional) | `stackoverflow_hot` | stackapps.com: raises 300 → 10,000 requests/day |
| `NCBI_API_KEY`, `SEMANTIC_SCHOLAR_API_KEY`, `COINGECKO_API_KEY`, `HUGGINGFACE_TOKEN` (optional) | higher limits | their sites |

Alerts and the LLM are set up in `.env` too; see [Alerts](#alerts) and [Summaries](#summaries).

Sources whose keys are missing are **skipped**, not failed; everything else keeps working.

---

## Quick start

`python scripts/setup_rest.py` walks through keys, watchlist, key test, backup and Windows
auto-start in one go. Or step by step:

```powershell
trend sources                 # what's configured and which keys are missing
trend validate                # ping every source once, store nothing (≈ 2 min)
trend collect                 # one pass over every source (≈ 2 min)
trend coldstart               # backfill everything with history (GDELT incl.) + detect + report (≈ 20–60 min)
trend dashboard               # explore, read the briefing, review trends (http://127.0.0.1:8000)
trend run --serve             # leave running: collect, score, alert, report + dashboard on schedule
```

The first week still improves day by day, but you get trends on day one: terms on sources
without their own history are judged against comparable sources (marked ◌ "day-one").
`trend coldstart --no-gdelt` is much faster if you want to look around first.

---

## Commands

All commands start with `trend`; `python -m trending_agent` works too.
Add `--help` to any command for its options.

### Global options

| Option | Meaning |
|---|---|
| `-v`, `--verbose` | Show debug messages in the terminal |
| `-q`, `--quiet` | Only warnings and errors |

Example: `trend -q collect`. The log file in `data/logs/` always gets full detail.

### `trend collect`

One collection pass over enabled sources, then extraction and term counting.

| Option | Meaning |
|---|---|
| `-s`, `--source ID` | Only this source, e.g. `-s hackernews_top` |
| `-c`, `--category NAME` | Only one category: `news`, `social`, `search`, `developer` … |
| `-w`, `--workers N` | Sources fetched at the same time (1–16, default 4 from settings) |

Output table columns:

| Column | Meaning |
|---|---|
| Status | `ok`, `skipped` (disabled or key missing), `error`, `circuit_open` (paused after 5 failures in a row, retried after 15 min) |
| Fetched | Items the source returned |
| New | Items stored for the first time |
| Dupes | Already stored, the same story via another feed, or a near-copy |
| Spam | Removed by the spam filter |
| Terms | Term mentions counted from the new items |
| Note | The reason for a skip or error |

Running `collect` twice in a row is safe: the second run shows mostly dupes.

### `trend backfill`

Loads past days so terms have a baseline from day one.

| Option | Meaning |
|---|---|
| `-d`, `--days N` | Days of history (1–365, default 30) |
| `-s`, `--source ID` | Only this source |
| `-a`, `--all` | Everything with history, GDELT included |
| `--gdelt` | Also load GDELT (sampled 15-minute files; large downloads) |
| `--gdelt-per-day N` | GDELT files per day (default 6; counts are scaled up to match live collection) |
| `--basic` | Only Wikipedia + Hacker News (+ GDELT with `--gdelt`), the v0.1 behaviour |

| Source | What's loaded |
|---|---|
| Wikipedia | Top articles per day for each configured language |
| Hacker News | Every story per day (via the Algolia search API) |
| GDELT | Sampled news files, with `--gdelt` / `--all` / `trend coldstart` |
| arXiv | Papers submitted each day (as many as the live runs that day would see) |
| OpenAlex, PubMed, bioRxiv, medRxiv | Works published / entered each day |
| Federal Register, openFDA | Documents published / recalls reported each day |
| Guardian | Articles per day (needs `GUARDIAN_API_KEY`; ~6 requests per day of history) |
| Any `json_api` source | If it has a `params.backfill` block (see `config/sources/news.yaml` → guardian_latest) |

RSS feeds, Reddit, GitHub, Google Trends, Bluesky and YouTube keep no usable
history. Until they have 7 days of their own, detection judges them with **day-one
baselines** (see [Detection](#detection)) and marks those trends ◌.

### `trend coldstart`

Day one in one command: full backfill (GDELT included) → detect → report.

| Option | Meaning |
|---|---|
| `-d`, `--days N` | Days of history (7–120, default 30) |
| `--gdelt-per-day N` | GDELT files per day (default 4 ≈ 1 GB for 30 days) |
| `--no-gdelt` | Skip GDELT: minutes instead of most of an hour, weaker news baseline |
| `--no-report` | Stop after detection |

### `trend brief`

Analyst briefing for today's top trends: written to `data/reports/<day>.brief.md` and printed.

| Option | Meaning |
|---|---|
| `-n`, `--top N` | Trends covered (default 10) |
| `--no-llm` | Rules only (fast; no model needed) |
| `--force` | Rewrite notes already written today |
| `--saved` | Use saved trends instead of re-running detection |

Each note: **what**, **why now**, **drivers**, **angle** (a practical way to use it early),
**watch next**, **risk**, **confidence**. The LLM is told to use only the stored headlines and
numbers. The daily report includes the briefing automatically (`llm.briefing` in settings).

### `trend dashboard`

Starts the local API and opens the dashboard (`http://127.0.0.1:8000/dashboard`).
`trend run --serve` serves the same page while the scheduler runs.

- **Trends**: filter by category, stage, outlook, day-one; 30-day chart with a dashed 3-day
  forecast, last 48 hours, spread path, sources, evidence, analyst note.
- **Breaking now**: the last 6 hours' accelerating terms.
- **Review & decision gate**: Yes/No buttons per trend; the four gate numbers update live and
  `docs/REVIEW_LOG.md` gets an auto-maintained section (your own text there is kept).
- **Look up any term** (top bar): 60-day chart and sources for any term ever seen.
- Keys: `j`/`k` move, `y`/`n` mark real or noise, `Esc` closes the term chart.

### `trend review`

Prints the decision gate from your reviews and rewrites the auto section of
`docs/REVIEW_LOG.md` (`--no-sync` / `--no-gate` to skip either).

Safe to run again: anything already stored is skipped, so counts are never doubled.
`scripts/backfill.py` does the same with the same options.

### `trend detect`

Scores trends from the stored counts, groups related ones, and saves them.

| Option | Meaning |
|---|---|
| `-n`, `--top N` | Trends to show (default 25) |
| `--min-score X` | Hide trends below this score |
| `--stage NAME` | Only `emerging`, `rising`, `peaking` or `fading` |
| `--save / --no-save` | Store results in the database (default: save) |
| `-S`, `--summarize` | Write one-line summaries (LLM if Ollama is running, otherwise plain) |
| `--alerts` | Send alerts for trends that qualify |

The footer explains what happened:
`terms scanned` · `spikes` (passed the z-score test) · `new` (passed the new-term
rule) · `dropped (one category only)` · `waiting for history` · `days of data`.

### `trend report`

Writes `data/reports/YYYY-MM-DD.md` and `.html` (runs detection and summaries first).

| Option | Meaning |
|---|---|
| `--date YYYY-MM-DD` | Report for a past day: detection is re-run as of the end of that day (not saved) |
| `-n`, `--top N` | Trends included (default 25) |
| `--html / --no-html` | Also write the HTML report (default: yes) |
| `--open` | Open the HTML report in your browser |
| `--show` | Also print the markdown report in the terminal |

### `trend run`

The scheduler. One long-running process that collects every source on its own
schedule, re-scores trends every hour (then writes summaries and sends alerts),
writes the report every day at 07:00, and cleans up old data at 03:30 (local time).

| Option | Meaning |
|---|---|
| `-l`, `--list` | Show the schedule and exit |
| `--no-initial` | Don't collect right away; wait for each source's schedule |
| `--serve` | Also run the local API in the same process ([API](#api)) |
| `--port N` | API port with `--serve` (default 8000) |

- On start it collects every interval source once (5 s apart), plus any daily
  source that hasn't succeeded in the last 20 hours.
- Jobs run **one at a time**. A job delayed by another still runs, and a job missed
  several times runs once.
- **Ctrl+C** stops it.
- **Run it as `trend run --serve`** and every other `trend` command (`report`, `brief`, `stats`,
  `detect`, `review`, `content make`, `backup`…) keeps working while it runs: the command sees the
  database is busy and runs inside the server instead, printing the same output. Only `run`,
  `serve` and `dashboard` can't be sent this way (the dashboard is already at http://127.0.0.1:8000).
- Plain `trend run` (no `--serve`) can't do this: other commands then say *Database busy*.

### `trend sources`

| Option | Meaning |
|---|---|
| *(none)* | Enabled sources: type, category, tier, schedule, status (`ready`, `missing KEY`, `no collector`) |
| `-a`, `--all` | Include disabled sources |
| `--check` | Health for the last 7 days: state (ok / failing / stale / paused / skipped), last success, runs, error %, new items per run, run time, problem |

### `trend validate`

Runs each source once **without storing anything** and shows status, item count, time
and a sample title. Use it after changing keys or config, or with `--all` to test a
disabled source before turning it on. Options: `-s ID`, `-c CATEGORY`, `-a/--all`,
`-w N` (parallel). Exit code 1 if any source errors. Same as `python scripts/validate_sources.py`.

### `trend serve`

Local read-only API on http://127.0.0.1:8000 (interactive docs at `/docs`). Options:
`--host`, `--port` (or `API_HOST`, `API_PORT` in `.env`). Can't run at the same time
as `trend run`; use `trend run --serve` for both.

### `trend alerts`

| Option | Meaning |
|---|---|
| `--test` | Send a test message to every configured channel and show which worked |
| *(none)* | Send alerts for the current trends now (cooldowns apply) |
| `-n`, `--dry-run` | Show what would be sent, send nothing |

### `trend export`

`trend export WHAT` writes CSV (default) or JSON to `data/exports/`.

| WHAT | Contents |
|---|---|
| `trends` | Current trends: label, score, stage, z, velocity, sources, categories, regions, summary, links |
| `history` | Score snapshots over time (for charts) |
| `series` | Daily counts per source for `--term NAME`, or for the top `-n` trends |
| `signals` | Collected items (title, link, source, time, metrics); `--source ID` to filter |
| `review` | Blank review sheet for today's top 25 (open in Excel/Sheets) |

Options: `-f csv|json`, `-o FILE`, `-d DAYS` (default 30), `-n TOP`, `--min-score`.

### `trend stats`

Runs, errors, items fetched and stored per day, new items per category, and disk use.
`-d DAYS` (default 7).

### `trend cleanup`

Deletes data past its retention period (see [Retention](#retention)). `-n/--dry-run`
shows what would go. `trend run` does this nightly.

### `trend backup`

Zips the database and state store into `data/backups/` (keeps the newest 14). Safe at
any time; `trend run` also does it nightly at 03:45. Options: `-k N` to keep N, `--to FOLDER`.
Set `backup.dir` in settings.yaml to another drive or a OneDrive folder for real
safety. To restore: stop everything, extract the zip into `data/db/`, start again.

### `trend version`

Prints the installed version.

### `trend content`

Drafts posts, articles and scripts from the day's best trends, checks every claim, and publishes only what you approve.
Full details are in [docs/CONTENT.md](docs/CONTENT.md).

| Command | What it does |
|---|---|
| `trend content` (or `trend content make`) | Make today's drafts. Options: `--dry-run`, `--trend "NBA Cup"`, `--format thread,blog`, `--force`, `--no-llm`. |
| `trend content list` | List drafts with their status (`draft`, `needs_fix`, `approved`, `published`, `rejected`). |
| `trend content show <id>` | Show one draft. |
| `trend content approve <id>` / `reject <id>` | Mark a draft approved or rejected. |
| `trend content preview <id>` | See what each channel would get. |
| `trend content publish <id>` | Publish an approved draft (Bluesky, Mastodon, WordPress draft, Discord). Terminal only. |
| `trend content metrics [--days 14]` | Fetch likes, reposts and replies. |
| `trend content stats [--days 28]` | Engagement by format and angle. |

Drafts are made automatically at 07:15 by `trend run` and saved in `data/content/<day>/`.

### Scripts

| Script | What it does |
|---|---|
| `python scripts/setup_rest.py` | Guided setup: environment, `.env` keys, Etsy source, watchlist, key test, first backup, Windows auto-start task, no sleep when plugged in (`--all-keys`, `--yes`, `--validate`, `--task-only`) |
| `python scripts/check_keys.py` | Tests each API key with one read-only request (`--phase1`, `--only NAME …`) |
| `python scripts/validate_sources.py` | Same as `trend validate` |
| `python scripts/backfill.py` | Same as `trend backfill` |
| `python scripts/export.py` | Same as `trend export` |
| `python -m trending_agent.collectors.telegram login` | One-time Telegram login (only if you use Telegram) |

### Makefile shortcuts

`make help` lists them: `setup`, `test`, `lint`, `validate`, `backfill`, `collect`, `detect`,
`report`, `run`, `run-api`, `serve`, `stats`, `health`, `cleanup`, `export`, `review`, plus `brief`, `dashboard`, `gate`, `coldstart`, `keys`, `sources`.
On Windows, install make first (`winget install GnuWin32.Make`) or run the commands directly.

---

## Sources

61 sources in 12 categories; 53 are enabled. The full list (ids, tiers, keys, limits)
is in [docs/SOURCES.md](docs/SOURCES.md). Tiers: **FREE-API** = official API ·
**FEED** = public feed or file · **APPROVAL** = needs an application · **SCRAPE** = no API, off by default.

| Category | Enabled, no key | Need a free key | Off |
|---|---|---|---|
| news | 95 RSS feeds, GDELT (global index + watch queries), EUR-Lex | Guardian, NYT | |
| search | Wikipedia top pages, Google Trends | | Naver |
| social | Hacker News, Bluesky (posts + trends), Mastodon trends | YouTube, Reddit (approval), Twitch | Telegram |
| developer | GitHub (token), npm, PyPI, crates.io, Docker Hub, Hugging Face, dev.to, Lobsters, Stack Overflow | | |
| charts | Apple App Store / Music / Podcasts / Books, Steam, Netflix Top 10, Open Library | TMDB, Last.fm | |
| academic | arXiv (AI + science), OpenAlex, PubMed, bioRxiv, medRxiv | | Semantic Scholar |
| finance | CoinGecko trending, SEC filings mentioning your terms | CoinMarketCap, FRED | |
| government | Federal Register, FDA recalls | Congress.gov (data.gov key) | |
| jobs_economy | Remotive | USAJobs, Adzuna | |
| local_events | NWS severe weather alerts | Ticketmaster | |
| commerce | | eBay (token) | Amazon, Kickstarter (scrape) |
| reviews | | | App Store reviews (add your app ids), Trustpilot (scrape) |

Watchlist-driven sources read their lists from `config/watchlists.yaml`: package
names (`npm_packages`, `pypi_packages`, `crates`, `docker_images`) and your terms
(SEC filings, Adzuna job counts).

### Turning a source on or off

In `config/sources/<category>.yaml`, set `enabled: true` or `enabled: false` on
the source. Test with `trend validate -s ID --all` first. Changes take effect on the
next command (restart `trend run`).

### Adding sources

- **An RSS feed:** add a line to `config/feeds/news_rss.yaml`:
  `- { name: my_feed, url: "https://example.com/rss.xml", region: US, lang: en }`
  (counted as its own source `rss_my_feed`).
- **A JSON API, CSV file or web page:** a YAML entry with `type: json_api`, `csv` or
  `scrape`; no code.
- **Telegram channels:** `pip install -e ".[sources]"`, put `TELEGRAM_API_ID`/`HASH`
  in `.env`, run `python -m trending_agent.collectors.telegram login` once, list your
  channels in `config/sources/social.yaml` and set `enabled: true`.

[docs/ADDING_A_SOURCE.md](docs/ADDING_A_SOURCE.md) has every option and a template for writing a collector.

---

## Features in detail

### Collection safety

- **Rate limits.** Each source has its own limit (`rate_limit:` in its config),
  e.g. `{ per_second: 10 }` or `{ per_minute: 25 }`.
- **Retries.** Network errors, 429 and 5xx responses are retried up to 3 times
  with growing waits. A `Retry-After` header is respected.
- **Circuit breaker.** After 5 failures in a row a source is paused for 15 minutes
  (`circuit_open`), so a broken site doesn't slow every run.
- **Never crashes a run.** One failing source or feed is reported; the rest continue.
- **User-Agent** includes your `CONTACT_EMAIL`, as Wikimedia and others ask.

### Raw copies

Every fetched item is saved (gzip JSON lines) under `data/raw/<source>/<date>.jsonl.gz`
before any cleaning, so nothing is lost if processing changes later.

### Cleaning

- HTML and boilerplate are removed from text, e.g. "The post … appeared first on …".
  Patterns live in `blocklist.yaml → strip_text`.
- Dates are converted to UTC. Future dates (bad feed clocks) are clamped.
- Tracking parameters are removed from links (`utm_*`, `fbclid` …).

### Language detection

Items without a language are detected automatically (text of 25+ characters,
80% confidence). Entity extraction runs on English; keywords work in any language.

### Region tagging

Items from "global" sources (world news, Hacker News, Bluesky …) get a country code
when their title names exactly **one** country, city, capital or US state ("Tokyo
stocks rally" → JP; "US-China talks" stays global). Words that are also common names
("Georgia", "Jordan", "Turkey") aren't matched alone, and lowercase "us" isn't the US.
Trends then carry regions, so you can filter by country in the API. Turn off with
`collect.geo: false`; add places with `geo.extra: { "Some Town": "XX" }` in settings.yaml.

### Sentiment (optional, off by default)

`collect.sentiment: true` adds a −1…+1 mood score to each English item (VADER if
installed via the `sources` extra, otherwise a built-in word list with negation). The
report then shows each trend's mood (positive / negative / mixed), which helps tell a
launch from a scandal. Treat it as a hint.

### Spam filter

An item is removed when it matches any of these rules:

| Rule | Removes |
|---|---|
| blocklist | Phrases in `blocklist.yaml → spam_phrases` |
| domain | Links to `blocklist.yaml → blocked_domains` |
| hashtag_spam | More than 10 hashtags |
| shouting | ALL-CAPS titles |
| repeated | "loooool" / "!!!!!!!!" style text |
| link_farm | Mostly links (3+) and little text |
| empty | No real words left |

Bluesky also has its own limits: at most 2 posts per account per sample, and no posts with
more than 5 hashtags. These remove most bot and shop accounts.

### De-duplication

An item is a duplicate when it has:
1. the same id from the same source,
2. the same link (after removing tracking parameters), even from another feed, or
3. near-identical text (64-bit SimHash within 3 bits), e.g. syndicated wire copy.

Sources marked `dedupe: id` (Wikipedia, Google Trends, YouTube, Bluesky trends)
only use rule 1, because the same page legitimately comes back every day.

### Term extraction

| Kind | How | Weight |
|---|---|---|
| Entity (person, company, place, product, event) | spaCy `en_core_web_sm`; GDELT's own name lists | 1.0 |
| Topic | The whole title, for sources where the title *is* the subject (Wikipedia, Google Trends, GitHub) | 1.0 |
| Hashtag / cashtag | `#tag`, `$NVDA` | 0.8 |
| Keyword | YAKE (any language) | 0.5 |

Each term counts **once per item**, and items keep at most 15 terms. Weights are multiplied
by the source's `weight`.

**One spelling per term:**
- **Matching:** "GPT-5", "GPT5" and "gpt 5" are matched automatically.
- **Your aliases:** `config/aliases.yaml` merges other names, e.g. `United States: [US, USA, U.S.]`.
- **Watchlist aliases:** aliases in `watchlists.yaml` are merged in too.
- **Ignored terms:** `blocklist.yaml → ignore_terms` drops generic words, weekdays, months and news outlet names.

### Term counts

Counts are stored per term, per source, per hour and per day. Items are counted at
their **published** time if it's within 48 hours, otherwise at the time they were collected.

### Detection

For each term with enough mentions:

```
baseline = median of the previous 28 days
spread   = median absolute deviation (at least 1)
z        = (today − baseline) / (1.4826 × spread)
```

- **Spike:** z ≥ 3 and at least 5 mentions (`settings.yaml → thresholds`).
- **Partial day:** after 25% of the day has passed, today's count is projected to a
  full day (capped at 4×), so a morning surge is caught.
- **History required:** a term needs **7 days** of history. A source counts toward a
  term only after it has 7 days of data, so a feed added yesterday can't fake spikes.
- **New-term rule:** a term never seen before that appears in **3+ sources** within
  24 hours (only sources with 3+ days of history count). This rule is off until the
  database has 3 days of data.
- **Cross-category confirmation:** at least 2 categories must each show the term
  above their own normal (z ≥ 2, 2+ mentions). Set `confirm.min_categories: 1` in
  `scoring.yaml` to allow single-category trends.
- **Tracking:** trends already found are re-scored for 14 days so you can watch
  them peak and fade.
- **Day-one baseline (v0.2):** terms on sources without 7 days of history are judged on
  their share of mentions compared with mature sources of the same kind (plus general
  word frequency). They need 3+ sources and 2+ categories, score ×0.85, and show as ◌
  "day-one". Details: `docs/SCORING.md` §10b.

### Velocity and life stage

- **Velocity** is the slope of the smoothed (EWMA) counts over the last 6 days.
- **Acceleration** is the change in velocity.

| Stage | Means |
|---|---|
| ✦ emerging | New or spiking, climbing, fewer than 3 categories |
| ▲ rising | Climbing, not slowing, 3+ categories |
| ● peaking | Flat (or slowing) while still well above normal |
| ▼ fading | Falling 3 days in a row, or back near normal |

### Score (0–100)

```
x = 0.30 × spike strength (z / 12)
  + 0.20 × velocity
  + 0.25 × categories (out of 5)
  + 0.10 × engagement (views/points/likes as a percentile within each source)
  + 0.10 × novelty (1 if first seen less than 7 days ago)
  + 0.05 × source quality (search 1.0, news 0.9, social 0.7 …)
  − 0.20 × concentration penalty (nearly all mentions from one source)

score = 100 × sigmoid(8 × (x − 0.45))
```

Every number is in `config/scoring.yaml`. Higher `sigmoid_k` spreads scores out;
`sigmoid_mid` is the x that scores 50.

### Grouping related trends

Two trends are folded into one entry when they are the same story:

- **Co-mention:** one's name is in at least half of the other's recent items
  ("Jensen Huang" in Nvidia stories).
- **Similar text:** their names and headlines are close. This uses built-in text hashing
  by default; with the `ml` extra, sentence-transformers matches by meaning instead.

The highest-scoring member leads and keeps its name. The others are listed as
"also: …", and their sources, categories and links are merged. Groups hold at most 6
terms, and a term only joins if it's related to the group as a whole, which stops long
chains.

Settings live in `settings.yaml → clustering`: `enabled`, `co_mention`, `max_group`, and
`method: hdbscan` to use HDBSCAN with the `ml` extra.

<a id="summaries"></a>
### Summaries (one sentence per trend)

- **With Ollama running:** the model gets the trend's name, categories and up to 8
  headlines, and writes one factual sentence of at most 30 words: what it is and why
  now. It's told not to invent facts; if the headlines don't make it clear, the
  sentence starts with "Unclear:".
- **Without a model, or if it fails:** a plain line is written instead, e.g. *Rising in
  news, social; e.g. "Hackers breach Air Force Cloud One platform" (bbc_world)*.
- **Caching:** a trend is only summarized again when its evidence changes or after
  12 hours (`llm.refresh_hours`).
- **Other models:** set `llm.provider: openai` and `LLM_API_URL` / `LLM_MODEL` to use
  LM Studio, llama.cpp or any OpenAI-compatible server.

Each trend also gets a "why" line of plain numbers, e.g. *38 mentions/day vs a normal
4/day (z 9.1); in news, social; 7 sources; first seen 2 days ago*. Its evidence is the
best 3–5 items, ranked by engagement within each source and by recency, one per
source first.

### Daily report

Written as `data/reports/YYYY-MM-DD.md` and `.html`:

1. **Top trends.** Rank, score, change since yesterday (Δ, or "new"), stage,
   categories, mini chart, top sources.
2. **Evidence.** For each trend: summary sentence, the why line, related terms, regions,
   mood (if sentiment is on), and up to 3 headlines linked to the source.
3. **New today.** Trends first seen in the last 24 hours.
4. **Watchlist movers.** Every watchlist term and brand with mentions: z-score
   (🔔 at z ≥ 4), mentions today, this week vs last week, 7-day chart. "—" means not
   enough history yet.
5. **Review.** A blank table to copy into `docs/REVIEW_LOG.md` (or `trend export review`).
6. **Source health.** Sources that are failing, stale or paused.

The **HTML version** is a single file that works offline. It has 14-day charts per
trend, a filter box, clickable headlines, and light/dark themes that follow your system.
Double-click it, or run `trend report --open`. The markdown version reads well in VS Code
(Ctrl+Shift+V), Obsidian or any markdown viewer.

<a id="alerts"></a>
### Alerts

An alert is sent when any of these happens:
- a trend scores ≥ `thresholds.alert_score` (80) and isn't fading,
- a watchlist term spikes (z ≥ `thresholds.alert_watchlist_z`, 4),
- a source starts failing or goes stale.

The same alert repeats at most once per 24 hours (`alerts.cooldown_hours`), unless a
trend's score rises 10+ points. Alerts are checked after every hourly detection while
`trend run` is running.

Fill in any of these in `.env`:

| Channel | `.env` | How |
|---|---|---|
| Discord | `DISCORD_WEBHOOK_URL` | Server Settings → Integrations → Webhooks → New Webhook → Copy URL |
| Slack | `SLACK_WEBHOOK_URL` | api.slack.com/messaging/webhooks |
| Phone push (ntfy) | `NTFY_TOPIC` | Install the ntfy app, subscribe to a long random topic name, put the same name here. Free, no account |
| Email | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_TO` | Gmail: smtp.gmail.com, 587, your address, an **app password** |

Then run `trend alerts --test`.

<a id="api"></a>
### Local API

`trend serve`, or `trend run --serve` alongside the scheduler. Docs at
http://127.0.0.1:8000/docs.

| Endpoint | Returns |
|---|---|
| `GET /trends?stage=&category=&region=&min_score=&limit=&days=` | Current trends |
| `GET /trends/{id}` | One trend: summary, why, related terms, evidence, 30-day series, score history |
| `GET /terms/{term}?days=60` | Daily counts per source for any term |
| `GET /search?q=` | Terms matching a word, with 7-day mentions |
| `GET /watchlist` | Watchlist movers |
| `GET /sources` | Source health |
| `GET /metrics` | Volume, errors, disk use |
| `GET /reports`, `/reports/latest`, `/reports/{date}` | Report files (HTML; `?format=md` for markdown) |
| `GET /health` | Status and counts |

It only listens on this computer. Set `API_HOST=0.0.0.0` to open it from your phone on
the same Wi-Fi. There is no login, so never expose it to the internet.

<a id="retention"></a>
### Retention

| Data | Kept | Setting |
|---|---|---|
| Raw copies (`data/raw`) | 90 days | `raw_retention_days` |
| Individual items (titles, links) | 180 days | `retention.signals_days` |
| Hourly term counts | 60 days | `retention.hourly_days` |
| Daily term counts, trends, trend history | forever | |
| Source run history | 180 days | `retention.runs_days` |
| Rotated logs | 30 days | `retention.log_days` |

Set any of these to 0 to keep forever. Cleanup runs nightly at 03:30 under `trend run`,
or on demand with `trend cleanup`.

### Source health

`trend sources --check`, the report and `/sources` show one state per source:

| State | Meaning |
|---|---|
| ok | Working |
| failing | 3+ failures in a row, or it has never succeeded |
| stale | No success for 3× its schedule interval (30 h for daily sources) |
| paused | Circuit breaker open (5 failures), retried automatically |
| skipped | Key missing |
| never_run | Configured but no runs yet |

Daily quota use is shown for sources with a `per_day` limit.

### Scheduler

See [`trend run`](#trend-run). Schedules use these formats:

| Format | Example |
|---|---|
| `every N m/h/d` | `every 15m`, `every 2h`, `every 1d` |
| `daily HH:MM` | `daily 06:30` (local time from `settings.yaml → timezone`) |
| `cron <expression>` | `cron 0 */2 * * *` |

---

## Configuration files

All in `config/`. YAML: indent with spaces, never tabs.

| File | What it controls |
|---|---|
| `settings.yaml` | Log level, time zone, paths, HTTP, collection (workers, geo, sentiment), scheduler (`run:`), clustering, LLM, retention, alerts, detection thresholds |
| `scoring.yaml` | Score weights and scaling, source quality, detection details (history needed, confirmation, new-term rule, tracking days) |
| `sources/*.yaml` | One file per category; each entry is one source (id, type, enabled, schedule, keys, rate limit, params, weight, region, lang) |
| `feeds/news_rss.yaml` | The news RSS feed list |
| `watchlists.yaml` | Terms and brands always tracked (Watchlist movers, alerts, SEC/Adzuna queries); package and image lists for the registry sources |
| `aliases.yaml` | Merge spellings into one term |
| `blocklist.yaml` | Spam phrases, blocked domains, ignored terms, text to strip |

### Most useful settings

`settings.yaml`:

```yaml
timezone: America/New_York     # report dates and daily schedules
collect:
  workers: 4                   # sources fetched in parallel by `trend collect`
  geo: true                    # tag items with the country their title names
  sentiment: false             # mood score per item
run:
  detect: "every 1h"           # + summaries + alerts
  report: "daily 07:00"        # md + html
  retention: "daily 03:30"
clustering:
  enabled: true
  co_mention: 0.5
llm:
  enabled: true                # falls back to plain summaries if Ollama isn't running
  max_trends: 25
alerts:
  enabled: true
  cooldown_hours: 24
thresholds:
  z_min: 3.0                   # lower = more (noisier) trends
  min_count: 5                 # mentions needed in a day
  new_term_min_sources: 3
  baseline_buckets: 28         # days of history in the baseline
  alert_score: 80              # alert when a trend scores this
  alert_watchlist_z: 4.0       # alert when a watchlist term spikes this hard
```

`scoring.yaml`:

```yaml
detection:
  confirm:
    min_categories: 2          # 1 = allow single-category trends
  min_history_buckets: { 1d: 7 }
  tracked_days: 14
```

A source entry:

```yaml
- id: hackernews_top           # unique, letters/digits/_/-
  type: hackernews             # which collector
  enabled: true
  tier: FREE-API
  schedule: "every 15m"
  auth_env: [SOME_KEY]         # keys required in .env (optional)
  rate_limit: { per_second: 10 }
  weight: 1.0                  # multiplies term weights (0–5)
  region: global
  lang: en
  title_is_term: false         # true when the title is the topic
  dedupe: id                   # only for daily snapshot sources
  params: { ... }              # collector-specific
```

---

## Data folder

| Path | Contents |
|---|---|
| `data/db/trending.duckdb` | Main database: signals, terms, term counts, trends, trend history, source runs |
| `data/db/state.sqlite` | Small state: last GDELT file, star/download counts, summary cache, alert cooldowns, Twitch token |
| `data/raw/<source>/<date>.jsonl.gz` | Raw copies of everything fetched |
| `data/reports/YYYY-MM-DD.md` / `.html` | Daily reports |
| `data/exports/` | `trend export` files |
| `data/logs/trending_agent.log` | Full debug log (rotates) |

**Back up** by copying `data/db/` while nothing is running.

**Start over** by stopping everything and deleting `data/db/trending.duckdb` and
`data/db/state.sqlite`, then re-running backfill.

**Look at the data yourself:**
```powershell
python -c "import duckdb; c=duckdb.connect('data/db/trending.duckdb', read_only=True); print(c.sql('select source, count(*) from signals group by 1 order by 2 desc'))"
```

---

## Daily routine and decision gate

**Daily (~10 minutes):**
1. Open the dashboard (`trend dashboard`, or the one `trend run --serve` keeps up) and read the briefing.
2. On **Review & decision gate**, mark each trend *real?*, *seen elsewhere first?*, *acted on?*
   (or `j`/`k` + `y`/`n` on the Trends tab). Answers go straight into `docs/REVIEW_LOG.md`.
3. Put noise in `blocklist.yaml → ignore_terms`, and add duplicates to `aliases.yaml`.

**Weekly:** the weekly summary and gate numbers fill themselves in; check `trend review`
and `trend sources --check`. (Prefer the old way? The report's Review table still works.)

<a id="decision-gate"></a>**Decision gate** (after 4–6 weeks): invest in paid sources only if

| Test | Pass |
|---|---|
| Top 25 that are real | ≥ 70% |
| Lead time on real trends you hadn't seen elsewhere | ≥ 3 days |
| Real trends still growing 2+ weeks later | ≥ 40% |
| Trends you acted on | some, with results |

---

## Troubleshooting

### Install and startup

**"Please be careful with folders in your working directory with the same name as your package…"**
This is a harmless setuptools warning. Ignore it if the install ends with "Successfully installed".

**`trend` is not recognized**
The virtual environment isn't active. Run `.venv\Scripts\Activate.ps1`; the prompt
should show `(.venv)`. Or use `python -m trending_agent …`.

**PowerShell: "running scripts is disabled on this system"**
Run once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again.

**`pytest` shows fewer tests than expected**
An update zip wasn't extracted into the right folder, or files weren't overwritten.
Re-extract into the project folder and choose overwrite. Each update's instructions give the expected count.

**`Can't find model 'en_core_web_sm'`**
Run `python -m spacy download en_core_web_sm` with the venv active. Without it a
simpler name finder is used and results are worse.

**`No module named 'websockets'` / time zone errors on Windows**
Re-run `pip install -e ".[dev,sources]"`.

**`Config error: …yaml item N (id): …`**
A YAML typo. The message names the file, the entry number and the field. Common causes are tabs
instead of spaces, a missing `:`, and an unknown `tier`.

### Collecting

**Wikipedia `HTTP 403`**
Set `CONTACT_EMAIL=you@example.com` in `.env`. Wikimedia blocks requests without a contact.

**Wikipedia `HTTP 429` during backfill**
Wikimedia is rate-limiting. The backfill waits and continues; it's slow but works.
To go faster, backfill fewer days: `trend backfill -s wikipedia_top --days 7`.

**Wikipedia shows 0 new, ~980 dupes**
That's normal: yesterday's list was already stored. It changes once a day.

**GDELT fetched 0, "GKG file not available yet"**
That's normal. GDELT announces a file a few minutes before uploading it, and the next run picks it up.

**`feed failed - <name>: HTTP 403 / 429 / timed out`**
That site is blocking or slowing automated requests. It's harmless. If one feed fails every
day, remove it from `config/feeds/news_rss.yaml`, or keep it in case it works from your network.

**NYT `HTTP 401`**
You probably copied the **App ID**, not the **Key**. In developer.nytimes.com → Apps
→ your app, copy the value under API Keys. Also check that **Most Popular API** is enabled.

**Guardian / GitHub / YouTube `401` or `403`**
The key is wrong or expired. Test it with `python scripts/check_keys.py --only guardian`.

<a id="reddit"></a>**Reddit: "Max clients have been reached" / "You've been blocked by network security"**
Reddit no longer lets new accounts create API apps freely.
- Search "Responsible Builder Policy" on support.reddithelp.com and submit the API access request.
- Approval can take days.
- Until then, leave the Reddit keys blank. The Reddit sources stay `skipped` and everything else works.
- "Blocked by network security" usually means a VPN or proxy is on. Log in first, or try another network.
- Devvit (Reddit's developer platform) can't be used for this: it only runs inside Reddit.

**`circuit_open`**
The source failed 5 times in a row and is paused for 15 minutes. Check its error with
`trend sources --check`.

### Detection and reports

**"No trends right now" / everything "waiting for history"**
This is expected in week 1:
- Terms need 7 days of data, and only sources with 7+ days count.
- Run `trend backfill --days 30` and keep `trend run` going.
- The footer of `trend detect` shows `days of data`.

**Many trends dropped as "one category only"**
Most of your active sources are in one category, or the others are still warming up.
More sources (keys) and time fix this. To test, set
`scoring.yaml → detection.confirm.min_categories: 1`.

**Trends are junk words ("people", "update", a site name)**
Add them to `config/blocklist.yaml → ignore_terms`.

**Same thing listed twice ("Trump" and "Donald Trump")**
Add an alias in `config/aliases.yaml`: `Donald Trump: [Trump]`. It applies to new data.

**Watchlist shows "—"**
The term has less than 7 days of history in sources that have been running for 7+ days.

### Running

**`Database busy: … is in use by another process`**
Only one process can hold the database. Start the scheduler as `trend run --serve` and commands run inside it
automatically. Otherwise stop `trend run` (Ctrl+C) or wait for the other command to finish.

**`trend run` stopped when I closed the terminal / the PC slept**
It only runs while the terminal is open and the computer is awake. See the [FAQ](#faq) for running it in the background.

**Where do I see what happened overnight?**
Check `data/logs/trending_agent.log`, `trend sources --check` and `trend stats`.

**`trend serve` says Database busy**
`trend run` is holding the database. Stop it and start `trend run --serve` instead,
which runs both in one process.

### Summaries, alerts and API

**Every summary starts with "Rising in …; e.g. …"**
These are the plain summaries, which means no LLM was reached. Check that Ollama is
running (`ollama list` in a terminal) and that the model in `OLLAMA_MODEL` is pulled
(`ollama pull llama3.1:8b`). The log says *model … is not pulled* when that's the
problem.

**Summaries are slow**
On a CPU-only PC, an 8B model takes 5–30 s per trend. Use a smaller model
(`OLLAMA_MODEL=llama3.2:3b` or `qwen2.5:3b`) or lower `llm.max_trends`. Summaries are
cached, so later runs are fast.

**`trend alerts --test` fails**

| Channel | Usual cause |
|---|---|
| discord `401/404` | The webhook URL was copied incompletely or deleted |
| email `SMTPAuthenticationError` | Gmail needs an *app password* (Google Account → Security → App passwords), not your normal password |
| ntfy | Nothing arrives? Check the app is subscribed to exactly the same topic name |

**No alerts arrive**
Alerts need a trend scoring 80+, which is rare in the first weeks. Check what would go
out with `trend alerts --dry-run`. To get more alerts, lower `thresholds.alert_score`.

**`FastAPI is not installed`**
Run `pip install -e ".[dev,sources]"` (or `".[api]"`).

### Specific sources

| Source | Message | Meaning |
|---|---|---|
| `apple_charts` | HTTP 403 | Apple blocks some networks, usually cloud servers or VPNs. Should work from home |
| `gdelt_watch` | HTTP 429 / connection reset | GDELT's search API is strict (one request per 5 s). It recovers by itself; or set `enabled: false` |
| `pypi_downloads` | slow (~2 min) | pypistats.org limits to about 5 requests a minute; it's a daily job |
| `semantic_scholar_watch` | 429 | Needs `SEMANTIC_SCHOLAR_API_KEY`; off by default |
| `stackoverflow_hot` | `throttle_violation` | 300 requests/day without a key; add `STACKEXCHANGE_KEY` |
| `twitch_top` | 401 | Wrong client secret, or the app isn't type "Confidential" |
| `telegram_channels` | not logged in | Run `python -m trending_agent.collectors.telegram login` once |
| `scrape` sources | robots.txt disallows | The site forbids automated access to that page, so it's never fetched |

---

## FAQ

**What does it cost?**
Nothing in Phase 1–2. Every source used is free, and the YouTube and GitHub quotas are
far above what this uses. The later LLM step runs locally on Ollama.

**How soon will results be useful?**
- Backfilled sources (Wikipedia, Hacker News) can be judged right away.
- The rest need about 7 days.
- Plan on roughly 2 weeks before the daily top 25 is worth reviewing seriously.

**Does it need to run 24/7?**
For best results, yes: gaps lower the counts for those hours. Short gaps are fine,
because detection uses daily totals and the first run after a gap catches up on
sources that keep history (GDELT, Hacker News).

**How do I keep it running in the background on Windows?**
The simplest option is to leave a terminal open with `trend run` and set Windows power settings to
never sleep while plugged in. Alternatively, use Task Scheduler with these settings:
- Trigger: "At log on"
- Action: `<project folder>\.venv\Scripts\trend.exe` with argument `run`, starting in the project folder
- Turn on "Run whether user is logged on or not"

**How much disk space does it use?**
With all keyless sources running (about 6,500 new items per day), expect roughly
100–200 MB per week of database growth plus small raw copies. A 30-day Hacker News
backfill adds about 90 MB. Retention keeps it bounded after 6 months: items are deleted
after 180 days and hourly counts after 60, while daily counts and trends stay. Check
with `trend stats` and adjust in `settings.yaml → retention`.

**Can I track my own topics?**
Yes. Add them to `config/watchlists.yaml` under `terms:` or `brands:`, with aliases:
`{ term: heat pump, aliases: [heat pumps, heatpump] }`. They appear in every report's
Watchlist movers, with a 🔔 when they spike.

**Can I make it more or less sensitive?**
- `thresholds.z_min` (default 3): lower means more trends, but noisier.
- `thresholds.min_count` (default 5).
- `confirm.min_categories` (default 2): 1 lets single-category trends through.

**Why no X/Twitter, TikTok or Instagram?**
They have no free API. They are the main candidates for the paid phase, which is exactly what
the decision gate is for.

**Is this allowed by the sources?**
- Only official APIs and public feeds are used, within their published limits.
- Sources marked SCRAPE are off by default.
- Reports store links and short metadata, not full articles.
- Bluesky posts are stored without author ids.

If you publish reports, check each source's terms first. The Guardian and NYT require attribution.

**Can I share a report?**
Yes. Reports contain trend names, scores and links only. Your `.env` and keys are never in them.

**Why does a trend show up as "fading" on its first day?**
It was already past its peak by the time it qualified. This is common for news events that
were big yesterday.

**What time zone is used?**
Data is stored in UTC. Report dates, `daily HH:MM` schedules and the 07:00 report use
`settings.yaml → timezone` (default America/New_York).

**I changed aliases or the blocklist. Do old counts change?**
No, only new data uses them. To rebuild, delete the database and backfill again.

**What happens if two update zips overlap?**
Always extract in the order given; later zips replace earlier files.

---

## Project layout

```
G:\WORKING-PROJECTS\Uncle_Jay_Knows_v0.3.1
├── config/                 settings, scoring, sources (12 files), feeds, watchlists, aliases, blocklist
├── data/                   database, raw copies, reports, exports, logs (not in git)
├── docs/                   REVIEW_LOG, SCORING, SOURCES, ADDING_A_SOURCE, CONTENT
├── scripts/                check_keys, backfill, validate_sources, export
├── tests/                  pytest suite + recorded fixtures (no network)
├── Makefile                shortcuts (make help)
├── docker-compose.yml      optional: agent + Ollama in containers on an always-on machine
└── trending_agent/
    ├── cli.py              the `trend` command
    ├── content/            drafts, checks, publishing and engagement (`trend content`)
    ├── core/               config, models, logging, rate limiter, retry, registry,
    │                       runner (collect pass), backfill, scheduler
    ├── collectors/         one file per source type (25 types)
    ├── processing/         normalize, language, geo (regions), spam filter, dedupe
    ├── extraction/         entities, keywords, hashtags, canonicalize, sentiment, pipeline
    ├── detection/          timeseries, baseline, spike, velocity, emergence,
    │                       correlate, lifecycle, engine
    ├── scoring/            score, rank
    ├── clustering/         embed (vectors), cluster (group related trends)
    ├── intelligence/       llm_client, summarize, explain (evidence + why)
    ├── output/             report_md, report_html, alerts, api, export
    ├── monitoring/         source_health, metrics, validate
    └── storage/            DuckDB + state store, raw store, retention, migrations
```

---

## Development and tests

```powershell
pytest                        # full suite, no network needed
pytest tests/test_detection.py -q
pytest -k bluesky
```

- Tests use a fake HTTP server and recorded responses in `tests/fixtures/`, so they never
  touch the internet or your real `data/` folder.
- **Adding a source type:**
  1. Subclass `BaseCollector` in `trending_agent/collectors/`, decorate it with `@register("name")`
     and implement `fetch()`, returning `list[Signal]`.
  2. Add a YAML entry.
  3. Record a fixture and write a test.
  4. Start with `weight: 0.5` until it proves itself.


## Content from trends (v0.3)

`trend content` drafts threads, blog posts, video scripts and newsletter items from the day's best trends,
checks every claim against the collected headlines, and publishes only what you approve (Bluesky,
Mastodon, WordPress, Discord). See [docs/CONTENT.md](docs/CONTENT.md).

---

## Known gaps

Found when checking this folder on 2026-12-14. None of them stop the program from running.

1. **`setup_ollama_alerts.ps1` is missing.** The "New in v0.3.1" section and the CHANGELOG describe it, but it is not in the project folder.
   Until it is restored, install Ollama from ollama.com, run `ollama pull llama3.1:8b` (or the model named in `.env`), and test alerts with `trend alerts --test`.
2. **`.env.example` is missing.** The README tells you to copy it, and `.gitignore` expects it. Without it, build `.env` by hand from the keys table in this file.
3. **The virtual environment folder here is `venv\`, not `.venv\`.** Commands in this file use `.venv`. Use whichever one actually exists in your copy. Both are in `.gitignore`.
4. **Stray files:** `test_mc.py` (a loose test at the top level), `tests/test_content.py.orig`, `trending_agent/storage/backup.py.orig`, and `config/watchlists.yaml.bak`. They are leftovers and can be moved aside once you have checked them.
5. **Disk use.** `data/db/trending.duckdb` is about 276 MB, and `data/backups/` holds six backups of about 45 MB each (about 280 MB). Tune `backup.keep` in `config/settings.yaml` or run `trend cleanup --dry-run` to see what would be removed.
6. **Private files in the folder:** `.env` (your API keys) and `data/.cli_token` (lets commands talk to a running copy). Both are meant to stay out of git. Do not share them, and do not include them if you zip or upload the project.
7. **Reddit sources need approved API access first.** The `reddit_*` sources stay skipped until that is done.

---

## Glossary

| Word | Plain meaning |
|---|---|
| **Signal** | One article, post, search, repo, video, paper, filing or chart entry from a source |
| **Term** | A person, company, product, place or keyword pulled out of signals |
| **Baseline** | A term's normal level, used to judge a spike |
| **Day-one detection** | Judging brand-new terms against a borrowed baseline until real history exists |
| **Confirmed** | Rising in two or more kinds of source |
| **Decision gate** | The 4 to 6 week check on whether paid sources are worth buying |
| **Backfill / coldstart** | Loading past days of history so detection has something to compare with |
| **LLM** | The AI model (Ollama, local) that writes the one-line summaries and drafts |
| **DuckDB** | The database file the program stores everything in |
| **Fact pack** | The numbered headlines and numbers the AI is allowed to use when drafting content |
