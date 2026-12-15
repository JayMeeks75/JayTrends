# Changelog

## 0.3.1 — 2026-12-02

- Renamed to **Uncle Jay Knows** in everything people see (dashboard, reports, alerts, docs). `trend` and
  `trending_agent` unchanged; the Windows task keeps its name `TrendingAgent`.
- `first_run.ps1`: Python check, venv, requirements, spaCy model, `.env` / `.env.txt` fix, setup menu.
- `setup_ollama_alerts.ps1`: install/start Ollama, pull the model, test it, test every alert channel.
- CLI commands run inside `trend run --serve` when it holds the database (`POST /api/cli`, token in
  `data/.cli_token`); `run`, `serve` and `dashboard` are never forwarded.
- Sources: `polymarket_events`, `alphavantage_most_active`, `producthunt_today` (65 configured, 57 on).
- Fix: backups failed on Windows (DuckDB file lock); now copied with `COPY FROM DATABASE`.
- Fix: `test_cli_content_smoke` depended on the calendar date.
- Security: Host and Origin checks on the local API; `.gitignore` covers `venv/`, `.env.*`, `*.bak`, `data/backups/`.
- Code: ruff config in `pyproject.toml`; 473 → 11 warnings. 248 tests.

## 0.3.0 — 2026-11-28

**Content from trends** (`trend content`, see docs/CONTENT.md)
- Picks the day's best trends (confirmed, growing/accelerating, score ≥ 40, not blocked, not drafted in 7 days).
- Fact pack per trend: briefing note, numbers, up to 8 numbered headlines. The local LLM sees only this.
- Formats: Bluesky/Mastodon thread, blog post, YouTube plan + script, 45-second short, newsletter item. The
  briefing's angle picks the formats (`config/content.yaml`).
- Checks: citations, links, numbers, copying, length, repeats, tone. One LLM repair pass; failures saved
  as `needs_fix`. Rules-based skeletons when no LLM is running.
- Review: editable files in `data/content/<day>/` (edits are re-read and re-checked), dashboard Content page
  (`/content`), `trend content list/show/approve/reject/preview`.
- Publishing: Bluesky (link and tag facets, threaded), Mastodon (Idempotency-Key, threaded), WordPress (as a
  WP draft), Discord. Approval required, no automatic retries, partial threads recorded. Publishing marks
  the trend "acted on" in the review log.
- Engagement: likes, reposts, replies from Bluesky and Mastodon (`trend content metrics`, daily 06:30).
  `trend content stats` by format and angle; better-performing formats go first per angle.
- Scheduler: `content` 07:15, `content_metrics` 06:30. Report: "Drafts ready" section. Table `content_items`
  (migration 003). API: `/api/content` (list, get, edit, status, make).
- 32 new tests (241 total).

## 0.2.1 — 2026-11-28

**Fixes**
- Secrets no longer reach the log or `source_runs`: `api-key=`, `token=`, `Bearer ...` and similar are shown as `***`
  (file and console logs, tracebacks included).
- `burst` option for rate limits; `gdelt_watch` and `pypi_downloads` now space requests evenly instead of
  firing back-to-back (the cause of their 429s).
- A 429 without `Retry-After` waits 10, 20, 40 s (`http.rate_limit_wait`) instead of 1-2 s.
- RSS: a feed that fails 3 runs in a row is skipped for 24 h (`feed_fail_limit`, `feed_cooldown_hours`);
  ETag / Last-Modified are sent back, so unchanged feeds answer 304. `stat_news` and `the_hindu` (403 to bots) off.
- GDELT GKG skips share-button "organizations" (Twitter, Facebook, Instagram ...; `params.ignore_names`).
  `scripts/clean_gkg_boilerplate.py --apply` removes the counts already stored.
- `ignore_terms` also apply at detection time, so blocklist edits take effect on stored data. Added company
  suffixes (LLC, Inc, Ltd ...) and publication-type boilerplate (Observational Study, Journal Article ...).
- Ollama: if `OLLAMA_MODEL` isn't pulled, the closest pulled model is used and logged (`llm.fallback_model`).
- Lint: no silent `except: pass`, `raise ... from`, explicit `zip(strict=)`.

**Report**
- At least `min_trends` (10) trends: on quiet days strong single-category spikes fill the list as runner-ups (◇),
  2+ sources each, no vague words or fragments of a listed trend. They are not saved as trends or briefed.
- Re-scored trends that have died down below `report_min_score` (15) are left out.
- 22 new tests (208 total).

## 0.2.0 — 2026-11-28

**Day one**
- Day-one detection on borrowed share-of-voice baselines (`detection/coldstart.py`); trends marked provisional (◌).
- `history(day)` for collectors; backfill now covers arXiv, OpenAlex, PubMed, bioRxiv, medRxiv, Federal Register,
  openFDA and any `json_api` source with a `params.backfill` block (Guardian set up).
- `trend coldstart`: backfill (GDELT included) → detect → report. `trend backfill --all / --basic`.

**Smarter detection**
- Forecast per trend: outlook, 7-day growth, next 3 days, 6-hour momentum, confidence (`detection/forecast.py`).
- Spread path and early-lead flag; "Breaking now" list (last 6 h, share-of-voice).
- A day-one read replaces a weak "tracked" re-score of the same term.

**Intelligence**
- Analyst briefing (`intelligence/briefing.py`, `trend brief`): what / why now / drivers / angle / watch next /
  risk / confidence per trend plus a daily headline; JSON mode for Ollama and OpenAI-compatible servers;
  rules-based fallback; cached per day.

**Dashboard & review**
- `trend dashboard` (`/dashboard`): filters, charts with forecast, 48-hour view, evidence, notes, term lookup,
  keyboard review.
- Reviews stored in the database, mirrored into `docs/REVIEW_LOG.md`; decision gate computed live (`trend review`).

**Other**
- Reports: Briefing section, Outlook column, day-one badge, Breaking now; `<day>.brief.md`.
- New tables (`002_v2_intelligence.sql`): trend_meta, briefings, reviews. New dependency: `wordfreq`.
- 14 new tests (186 total).
