# Sources

Every source: what it gives, access tier, keys, limits and status. 65 configured,
57 enabled. Live status: `trend sources` (configured), `trend sources --all`
(including off), `trend validate` (ping each now), `trend sources --check` (7-day health).

**Tiers**

| Tier | Meaning |
|---|---|
| FREE-API | Official API, free (key or no key) |
| FEED | Public RSS/Atom/JSON feed or CSV download |
| APPROVAL | Official API that needs an application first |
| PAID-API | Costs money (Phase 3 only, if the decision gate passes) |
| SCRAPE | Public web page, no API. **Off by default.** robots.txt is always checked; read the site's terms before enabling |

**Status**

| Status | Meaning |
|---|---|
| ✅ on | Enabled; needs nothing |
| 🔑 key | Enabled; runs once its key is in `.env` (skipped until then) |
| off | `enabled: false`: scrape sources, sources that need setup (your app ids, Telegram login) or that are rate-limited without a key |

**Rate limits.** The "Our limit" column is what Uncle Jay Knows enforces per source
(`rate_limit:` in the YAML: `per_second`, `per_minute`, `per_hour`, `per_day`), always
below the provider's published limit. Retries (3, with backoff, honoring
`Retry-After`) and the circuit breaker (5 failures → 15-minute pause) apply to every
source. "default" = no extra limit beyond politeness.

**Title is the term.** Sources marked "= term" (Wikipedia, Google Trends, GitHub,
charts, packages, SEC, Twitch, Steam, Netflix ...) count each item's title as one
topic, in addition to what's extracted from the text.

**Watchlist-driven.** `npm_downloads`, `pypi_downloads`, `crates_downloads`,
`docker_pulls`, `sec_filings`, `adzuna_watch`, `ebay_watch`, `semantic_scholar_watch`
read their lists from `config/watchlists.yaml`.

---

## All sources by category

### news

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `news_rss` | rss | FEED | – | every 30m | 4/s | ✅ on | 95 outlet feeds (list below); each feed is its own source `rss_<name>` |
| `guardian_latest` | json_api | FREE-API | `GUARDIAN_API_KEY` | every 30m | 1/s, 500/day | 🔑 key | Newest Guardian articles |
| `nyt_most_viewed` | json_api | FREE-API | `NYT_API_KEY` | every 6h | 5/min, 500/day | 🔑 key | NYT most viewed, last day |
| `gdelt_gkg` | gdelt | FREE-API | – | every 15m | 1/s | ✅ on | Global news index, new file every 15 min: people, organizations, themes, country, tone per article |
| `gdelt_watch` | gdelt | FREE-API | – | every 1h | 10/min | ✅ on | GDELT article search for `params.queries` (last hour) |

### search

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `wikipedia_top` | wikipedia | FREE-API | – | daily 06:30 | 20/s | ✅ on | Top 200 articles/day in en, de, es, fr, ja Wikipedia; title = term |
| `google_trends` | google_trends | FEED | – | every 1h | 10/min | ✅ on | "Trending now" searches in US, GB, CA, AU, IN with traffic estimate + 3 headlines; query = term |
| `naver_datalab` | naver | FREE-API | `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | daily 07:00 | default | off | Korea search trends (no collector yet) |

### social

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `reddit_tech` | reddit | FREE-API | `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT` | every 30m | 30/min | 🔑 key | Rising posts in tech subreddits |
| `reddit_business` | reddit | FREE-API | `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT` | every 30m | 30/min | 🔑 key | Rising posts in business/finance subreddits |
| `reddit_culture` | reddit | FREE-API | `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT` | every 30m | 30/min | 🔑 key | Hot posts in culture subreddits |
| `reddit_news` | reddit | FREE-API | `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT` | every 30m | 30/min | 🔑 key | Rising posts in news subreddits |
| `hackernews_top` | hackernews | FREE-API | – | every 15m | 10/s | ✅ on | Top + new stories with points, comments, rank |
| `bluesky_firehose` | bluesky_firehose | FREE-API | – | every 30m | default | ✅ on | 60-second sample of live English posts (~500–700). Max 2 per account, no 6+ hashtag posts, no replies. No author ids or links stored |
| `bluesky_trends` | bluesky_trends | FREE-API | – | every 1h | default | ✅ on | Bluesky's trending topics with post counts |
| `youtube_popular` | youtube | FREE-API | `YOUTUBE_API_KEY` | every 3h | default | 🔑 key | Most popular 50 videos in US, GB, CA, IN with views, likes, comments, tags |
| `mastodon_trends` | mastodon | FREE-API | – | every 1h | 2/s | ✅ on | Trending hashtags, links and posts on mastodon.social, fosstodon.org, mastodon.online (posts stored without accounts) |
| `twitch_top` | twitch | FREE-API | `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` | every 1h | 60/min | 🔑 key | Top 50 games/categories by live viewers |
| `telegram_channels` | telegram | FREE-API | `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | every 30m | default | off | New posts from public channels you list (one-time login) |

### developer

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `github_new_repos` | github | FREE-API | `GITHUB_TOKEN` | every 1h | 25/min | 🔑 key | Repos created in the last 7 days with 20+ stars, star velocity; repo = term |
| `npm_downloads` | package_registry | FREE-API | – | daily 08:00 | 5/s | ✅ on | Daily downloads for `watchlists.yaml → npm_packages`, with growth vs last run |
| `pypi_downloads` | package_registry | FREE-API | – | daily 08:15 | 5/min | ✅ on | Daily downloads for `pypi_packages` |
| `crates_downloads` | package_registry | FREE-API | – | daily 08:30 | 1/s | ✅ on | Recent downloads for `crates` |
| `docker_pulls` | package_registry | FREE-API | – | daily 08:45 | 1/s | ✅ on | Total pulls for `docker_images` |
| `crates_most_downloaded` | json_api | FREE-API | – | daily 08:30 | 1/s | ✅ on | crates.io most downloaded recently |
| `crates_new` | json_api | FREE-API | – | every 6h | 1/s | ✅ on | Brand-new crates |
| `huggingface_trending` | huggingface | FREE-API | – | every 6h | 30/min | ✅ on | Trending models, spaces, datasets (30 each) with likes/downloads |
| `devto_top` | json_api | FREE-API | – | every 6h | 1/s | ✅ on | Top dev.to articles |
| `lobsters_hottest` | json_api | FEED | – | every 1h | 1/s | ✅ on | Lobsters front page |
| `stackoverflow_hot` | json_api | FREE-API | – | every 3h | 1/s | ✅ on | Hot Stack Overflow questions with tags |

### charts

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `apple_charts` | apple_charts | FEED | – | daily 09:30 | 2/s | ✅ on | App Store free/paid, Apple Music most played, Podcasts, Books (US, GB) |
| `steam_games` | steam | FREE-API | – | daily 09:00 | 1/s | ✅ on | SteamSpy 2-week top + Steam most played, with players |
| `netflix_top10` | csv | FEED | – | daily 12:00 | default | ✅ on | Netflix global weekly Top 10 (films + TV) |
| `openlibrary_trending` | json_api | FREE-API | – | daily 10:30 | 1/s | ✅ on | Open Library trending books today |
| `tmdb_trending` | json_api | FREE-API | `TMDB_API_KEY` | every 6h | 2/s | 🔑 key | Trending movies + TV today |
| `lastfm_top_tracks` | json_api | FREE-API | `LASTFM_API_KEY` | daily 11:00 | 2/s | 🔑 key | Last.fm global top 50 tracks |

### academic

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `arxiv_ai` | academic | FREE-API | – | every 6h | 0.33/s | ✅ on | Newest papers in cs.AI, cs.LG, cs.CL, cs.CV, cs.RO |
| `arxiv_science` | academic | FREE-API | – | every 12h | 0.33/s | ✅ on | Newest papers in quantum, materials, applied physics, biomolecules, systems |
| `openalex_new` | academic | FREE-API | – | daily 05:00 | 5/s | ✅ on | Newest English works across all fields, with topic |
| `pubmed_new` | academic | FREE-API | – | daily 05:15 | 2/s | ✅ on | Newest PubMed records |
| `biorxiv_new` | academic | FREE-API | – | daily 05:30 | 1/s | ✅ on | New bioRxiv preprints |
| `medrxiv_new` | academic | FREE-API | – | daily 05:45 | 1/s | ✅ on | New medRxiv preprints |
| `semantic_scholar_watch` | academic | FREE-API | – | daily 06:00 | 0.5/s | off | Papers matching your watchlist terms |

### finance

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `coingecko_trending` | crypto | FREE-API | – | every 3h | 10/min | ✅ on | Most-searched coins + categories on CoinGecko (24 h) |
| `cmc_movers` | crypto | FREE-API | `CMC_API_KEY` | every 6h | 10/min | 🔑 key | Biggest 24 h movers with $1M+ volume |
| `sec_filings` | sec_edgar | FREE-API | – | daily 10:00 | 2/s | ✅ on | SEC filings (8-K, 10-K, 10-Q, S-1, 6-K) mentioning your watchlist terms; each filing = 1 mention |
| `fred_releases` | json_api | FREE-API | `FRED_API_KEY` | daily 15:00 | 1/s | 🔑 key | Newest US economic data series updates |
| `polymarket_events` | json_api | FREE-API | – | every 3h | 2/s | ✅ on | Prediction markets with the most money traded in the last 24 h |
| `alphavantage_most_active` | json_api | FREE-API | `ALPHAVANTAGE_API_KEY` | daily 17:00 | 5/min, 25/day | 🔑 key | Most actively traded US stocks today |

### government

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `federal_register` | gov | FREE-API | – | every 6h | 1/s | ✅ on | New rules, proposed rules, notices, presidential documents |
| `fda_recalls` | gov | FREE-API | – | daily 11:00 | 1/s | ✅ on | Food, drug and device recalls (last 14 days) |
| `congress_bills` | gov | FREE-API | `DATA_GOV_API_KEY` | every 6h | 1/s | 🔑 key | Bills with the latest actions |
| `eurlex_recent` | rss | FEED | – | daily 12:30 | 1/s | ✅ on | New acts in the EU Official Journal (L series) |

### jobs_economy

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `remotive_jobs` | json_api | FREE-API | – | daily 07:30 | 2/min | ✅ on | Remote job postings with tags |
| `usajobs_new` | json_api | FREE-API | `USAJOBS_API_KEY`, `USAJOBS_EMAIL` | daily 07:45 | 1/s | 🔑 key | US federal jobs posted in the last day |
| `adzuna_watch` | json_api | FREE-API | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | daily 08:00 | 1/s | 🔑 key | Job ad counts per watchlist term (US) |

### local_events

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `nws_alerts` | json_api | FREE-API | – | every 1h | 1/s | ✅ on | Active severe/extreme US weather alerts |
| `ticketmaster_new` | json_api | FREE-API | `TICKETMASTER_API_KEY` | daily 13:30 | 2/s | 🔑 key | Events going on sale |

### commerce

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `ebay_watch` | json_api | FREE-API | `EBAY_APP_TOKEN` | daily 13:00 | 1/s | off | Newly listed eBay items for your watchlist terms |
| `amazon_movers` | scrape | SCRAPE | – | daily 14:00 | 1/min | off | Amazon Movers & Shakers (scrape; terms forbid it) |
| `kickstarter_popular` | scrape | SCRAPE | – | daily 14:30 | 1/min | off | Popular Kickstarter projects (scrape) |
| `producthunt_today` | json_api | FREE-API | `PRODUCTHUNT_TOKEN` | every 6h | 10/min | 🔑 key | Today's top-ranked product launches (non-commercial use only) |

### reviews

| Id | Type | Tier | Key | Schedule | Our limit | Status | Gives |
|---|---|---|---|---|---|---|---|
| `appstore_reviews` | json_api | FEED | – | every 6h | 1/s | off | Newest App Store reviews for apps you list |
| `trustpilot_company` | scrape | SCRAPE | – | daily 15:30 | 1/min | off | Trustpilot reviews (scrape; terms restrict it) |

**Provider limits worth knowing:** YouTube 10,000 units/day (this uses 32); GitHub
search 30/min with a token; Guardian 500/day; NYT 500/day; SEC 10/s with a contact
email; arXiv 1 request per 3 s; crates.io 1/s; pypistats ~5/min; SteamSpy 1/s; GDELT
DOC 1 per 5 s; Stack Exchange 300/day without a key; Remotive a few requests/day;
Ticketmaster 5,000/day; Twitch 800/min.

**Measured from a cloud server (Nov 2026):**
- Every keyless source answered except `apple_charts` (403: Apple blocks cloud IPs)
  and `gdelt_watch` (429/reset, which is intermittent). Both should work from a home connection.
- A full pass over all enabled sources takes about 2 minutes and stores about 6,500 new items.

---

## News RSS feeds (95)

`config/feeds/news_rss.yaml`. Set `enabled: false` on a line to switch one feed off.

| Topic | Feeds |
|---|---|
| General (29) | npr_news, nyt_home, cbs_news, abc_news, fox_news, wsj_world, bbc_world, guardian_world, independent, sky_news, aljazeera, dw, france24, euronews, cbc, abc_au, scmp, japan_times, the_hindu, times_of_india, straits_times, gnews_top_us, spiegel, tagesschau, le_monde, el_pais, repubblica, nhk, g1_globo |
| Politics (2) | politico, the_hill |
| Tech (27) | gnews_tech, techcrunch, the_verge, ars_technica, wired, engadget, venturebeat, zdnet, cnet, techradar, mit_tech_review, the_register, toms_hardware, gizmodo, mashable, the_next_web, nine_to_five_mac, nine_to_five_goog, slashdot, hackaday, bbc_tech, guardian_tech, nyt_tech, npr_tech, github_blog, google_blog, openai_news |
| Business (13) | gnews_business, cnbc_top, cnbc_tech, marketwatch, yahoo_finance, nyt_business, npr_business, bbc_business, guardian_business, economist, ft_home, fortune, business_insider |
| Science (5) | gnews_science, sciencedaily, new_scientist, nature, nasa |
| Sports (4) | gnews_sports, espn, cbs_sports, bbc_sport |
| Gaming (4) | polygon, kotaku, pc_gamer, eurogamer |
| Entertainment (3) | gnews_entertain, variety, hollywood_rep |
| Music (3) | billboard, rolling_stone, pitchfork |
| Health (2) | gnews_health, stat_news |
| Crypto (2) | coindesk, cointelegraph |
| Lifestyle (1) | lifehacker |

Regions: US 53 · GB 15 · global 11 · DE 3 · FR 2 · JP 2 · IN 2 · CA, AU, HK, SG, ES, IT, BR 1 each.

Reuters and AP have no public RSS any more; their stories arrive through the Google
News feeds (`gnews_*`).

**Known blockers:**
- `cnbc_top`, `cnbc_tech`, `stat_news` and `the_hindu` (403) and `venturebeat` and
  `independent` (429) block some networks. They're harmless when they fail.
- `cbc` sometimes times out.

---

## Not enabled (and why)

### Off by default (SCRAPE): enable only after checking terms

Configured with `type: scrape` and `enabled: false`: Amazon Movers & Shakers,
Kickstarter, Trustpilot. Candidates you could add the same way (check terms first):
GitHub Trending page, TikTok Creative Center, Pinterest Trends, Google Play charts,
Spotify Charts, FlixPatrol, Indiegogo, Weibo, Bilibili, Zhihu, TSA checkpoint numbers.

### Needs approval or money (Phase 3 candidates)

| Source | Tier | Note |
|---|---|---|
| X / Twitter API | PAID-API | Basic tier minimum |
| Threads API | APPROVAL | limited keyword search |
| TikTok Research API | APPROVAL | academic/nonprofit only |
| Google Trends API (alpha) | APPROVAL | |
| Amazon PA-API 5 | APPROVAL | needs affiliate sales |
| Meetup GraphQL | APPROVAL | Pro account |
| NewsAPI.org | PAID-API | free tier is dev-only |
| Yelp Fusion | PAID-API | |
| Brandwatch, Talkwalker, Meltwater, Semrush, Ahrefs … | PAID-API | enterprise contracts |

### Not used, and why

| Source | Reason |
|---|---|
| Private messaging, dating apps, cloud storage, payment apps | Private data; collecting it would violate their terms and privacy law |
| Analytics, CRM, project tools, email platforms | Only your own account's data (could return as opt-in private connectors) |
| Fitness / health apps | Personal health data, no public aggregate |
| Bing News Search API | Retired by Microsoft (Aug 2025) |
| Google Podcasts, Papers with Code, Funimation, Eventful | Shut down or merged |
| 8kun | Extremist content risk, low value |
