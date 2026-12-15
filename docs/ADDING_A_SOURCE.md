# Adding a Source

There are four ways, from easiest to most work. Use the first one that fits.

| Way | Use for | Code? |
|---|---|---|
| A. Add an RSS feed | Any site with an RSS/Atom feed | No |
| B. Configure a JSON API (`json_api`) | A REST API that returns a list of items | No |
| C. Re-use an existing collector | More regions, subreddits, packages, arXiv categories, Mastodon instances, charts … | No |
| E. CSV/TSV download (`csv`) | Data files: Netflix Top 10, Zillow, data portals | No |
| F. Web page (`scrape`) | A public page with no API (off by default; check terms) | No |
| D. Write a collector | Anything else (websockets, zip files, special auth, paging) | Yes |

---

## Checklist (every new source)

1. **Access tier.** Is there an official API or feed? Decide FREE-API / FEED /
   APPROVAL / PAID-API / SCRAPE.
2. **Terms and limits.** Read the terms of use and the rate limit.
   - SCRAPE sources start `enabled: false`, and only after robots.txt and the terms allow it.
   - Only public content. No private messages or personal data.
   - Don't store author names or ids unless they're needed.
3. **Key.** If one is needed, add a line to `.env.example` (and your `.env`), and a
   check in `scripts/check_keys.py`.
4. **Config entry.** Add it in `config/sources/<category>.yaml` (see below).
5. **Rate limit.** Set it below the provider's limit.
6. **Weight.** Start at `weight: 0.5` until it proves useful. Optionally set
   `source_quality.by_source` in `scoring.yaml`.
7. **Test once.** Run `trend validate -s <id> --all` (nothing stored), then
   `trend collect -s <id> -v`, and look at the stored items (see
   [Checking the result](#checking-the-result)).
8. **Fixture and test** (way D, and recommended for B). Save a real response in
   `tests/fixtures/` and add a test (see [Tests](#tests)).
9. **Docs.** Add a row to `docs/SOURCES.md`.
10. **Watch it.** Check `trend sources --check` after a day. Look for noise in the report
    and fix it with `blocklist.yaml` or `aliases.yaml`.

---

## Choosing a category

The category matters: a trend must show up in **2+ categories** to count, so put
the source where it independently represents that kind of attention.

| Category | For |
|---|---|
| `search` | What people look up (Google Trends, Wikipedia) |
| `social` | What people post and vote on (Reddit, HN, Bluesky, YouTube) |
| `news` | Published journalism (RSS, GDELT, Guardian) |
| `developer` | Code and packages (GitHub, npm, PyPI, Hugging Face) |
| `commerce` | Products and shopping |
| `charts` | Apps, music, games, movies, books rankings |
| `academic` | Papers and preprints |
| `finance` | Markets, crypto, filings |
| `government` | Regulation, legislation, recalls, patents |
| `jobs_economy` | Job postings, housing, economic data |
| `local_events` | Events, weather |
| `reviews` | Product and app reviews |

The category defaults to the YAML file name, so a source in `sources/news.yaml` is
`news` unless it sets `category:`.

---

## Source entry: every field

```yaml
- id: my_source                 # unique; letters, digits, _ and -
  type: json_api                # collector type, see the table under C
  enabled: true
  tier: FREE-API                # FREE-API | FEED | APPROVAL | PAID-API | SCRAPE
  category: news                # optional; defaults to the file name
  schedule: "every 1h"          # "every 15m" | "daily 06:30" | "cron 0 */2 * * *"
  auth_env: [MY_API_KEY]        # keys required in .env; source is skipped until set
  rate_limit: { per_second: 1 } # per_second / per_minute / per_hour / per_day (any combination)
  timeout: 20                   # seconds per request (default from settings.yaml)
  weight: 0.5                   # multiplies term weights (0–5)
  region: global                # ISO country code or "global"
  lang: en                      # set if the source is one language; otherwise detected
  title_is_term: false          # true when the title IS the topic (a search query, an article name)
  dedupe: id                    # only for daily snapshots where the same URL returns every day
  url: "https://..."            # used by rss and json_api
  params: { }                   # collector-specific
```

### `title_is_term`
Use it when each item's title is one topic, such as "Thanksgiving" on Wikipedia, a Google
search query or a repo name. The whole title becomes one term (weight 1.0) in addition to
anything extracted from the text. Don't use it for headlines.

### `dedupe: id`
Normally an item is a duplicate if its link was seen before. Ranked lists and
snapshots (top articles today, popular videos today) return the same link every
day, and each day *should* count. For those:
1. Make the item id change daily, e.g. include the date in `native_id`, or use
   `id_per: day` in json_api.
2. Set `dedupe: id`.

---

## A. Add an RSS feed

Add one line to `config/feeds/news_rss.yaml` under `feeds:`:

```yaml
  - { name: my_outlet, url: "https://example.com/feed.xml", lang: en, region: US, topic: tech }
```

- `name` becomes the source id `rss_my_outlet`.
- `topic` is only for your own reference.
- `enabled: false` turns the feed off without deleting it.

Test it with `trend collect -s news_rss` and check the log for `feed failed - my_outlet`.

**A feed for another category** (for example a science journal feed that should count as
`academic`): add a separate source with `type: rss`:

```yaml
- id: journals_rss
  type: rss
  category: academic
  tier: FEED
  schedule: "every 2h"
  rate_limit: { per_second: 2 }
  params:
    feeds:
      - { name: plos_one, url: "https://journals.plos.org/plosone/feed/atom", lang: en }
```

`params.feeds_file: feeds/some_file.yaml` (path relative to `config/`) or a single `url:` also work. Other params: `max_age_days` (default 3), `max_per_feed` (default 50).

---

## B. Configure a JSON API (no code)

`type: json_api` covers most REST APIs. Paths are simple JSONPath (`$.a.b[0].c`).

```yaml
- id: devto_top
  type: json_api
  tier: FREE-API
  category: developer
  schedule: "every 6h"
  rate_limit: { per_second: 1 }
  weight: 0.5
  url: https://dev.to/api/articles
  params:
    query: { top: 1, per_page: 50 }          # query string; "${ENV_NAME}" inserts a key from .env
    headers: {}                              # "${ENV_NAME}" works here too
    items_path: "$"                          # where the list of items is
    mapping:                                 # signal field -> path in each item
      native_id: "$.id"
      title: "$.title"
      text: "$.description"
      url: "$.url"
      published_at: "$.published_at"
      metrics.score: "$.public_reactions_count"
      metrics.comments: "$.comments_count"
      metrics.rank: "@rank"                  # @rank = position in the list (1-based)
```

**All params:**

| Param | Meaning |
|---|---|
| `method` | `GET` (default) or `POST` |
| `body` | JSON body for POST (`${ENV}` allowed) |
| `query`, `headers` | Request query and headers (`${ENV}` allowed) |
| `items_path` | Path to the list; omit if the whole response is one item |
| `mapping` | `native_id`, `title`, `text`, `url`, `published_at`, `lang`, `region`, `metrics.<name>` |
| `iterate` | List of values; one request per value, `{item}` replaced in url/query |
| `iterate_from` | Take that list from a key in `config/watchlists.yaml` (e.g. `npm_packages`) |
| `id_per` | `day`: a new id each day, for counters like downloads (use with `dedupe: id`) |
| `max_items` | Keep only the first N items |
| `title_template` | e.g. `"{title} ({item})"` |
| `url_template` | Build a link from item fields, e.g. `"https://site/{id}"` |

**Metrics.** Name engagement numbers `views`, `score`, `stars`, `points`, `upvotes`,
`posts`, `likes` or `comments`; the score's engagement part uses the first one found.
Strings like `"1,200"` are converted automatically.

**Keys:** `auth_env: [MY_KEY]` plus `query: { api_key: "${MY_KEY}" }`.

---

## C. Re-use an existing collector

Copy an existing entry, give it a new `id`, change its `params`:

```yaml
# More Google Trends regions as a separate source
- id: google_trends_eu
  type: google_trends
  tier: FEED
  title_is_term: true
  dedupe: id
  schedule: "every 1h"
  rate_limit: { per_minute: 10 }
  params: { geos: [DE, FR, ES, IT], max_news: 3 }
```

The params each collector accepts are documented at the top of its file in
`trending_agent/collectors/`:

| Type | File | Key params |
|---|---|---|
| `rss` | generic_rss.py | `feeds`, `feeds_file`, `max_age_days`, `max_per_feed` |
| `json_api` | generic_json_api.py | `query`, `items_path`, `mapping`, `iterate`, `iterate_from`, `id_per` |
| `csv` | generic_csv.py | `delimiter`, `where`, `latest_by`, `mapping` (column or `{col}` template) |
| `scrape` | generic_scrape.py | `item`, `title`, `link` (`sel@attr`), `text`, `metrics`, `id_per` |
| `gdelt` | gdelt.py | `mode: gkg` (15-min files) or `doc` + `queries` |
| `wikipedia` | wikipedia.py | `projects`, `top_n` |
| `google_trends` | google_trends.py | `geos`, `max_news` |
| `hackernews` | hackernews.py | `lists`, `limit`, `min_score` |
| `reddit` | reddit.py | `subreddits`, `listing` (hot/rising/new/top), `limit` |
| `bluesky_firehose` / `bluesky_trends` | bluesky_firehose.py | `sample_seconds`, `langs`, `max_per_author`, `max_hashtags` / `limit` |
| `mastodon` | mastodon.py | `instances`, `kinds` (tags/links/statuses), `limit` |
| `youtube` | youtube.py | `regions`, `max_results`, `category_id` |
| `twitch` | twitch.py | `games`, `streams_pages` |
| `telegram` | telegram.py | `channels`, `per_channel` |
| `github` | github.py | `created_within_days`, `min_stars`, `queries`, `pages` |
| `package_registry` | package_registries.py | `registry` (npm/pypi/crates/docker), `packages`, `packages_from` |
| `huggingface` | huggingface.py | `kinds` (models/spaces/datasets), `limit` |
| `apple_charts` | apple_charts.py | `countries`, `charts` (media/chart/type), `limit` |
| `steam` | steam.py | `lists` (top100in2weeks, top100forever, most_played), `limit` |
| `crypto` | crypto.py | `provider` (coingecko/coinmarketcap), `include` |
| `sec_edgar` | sec_edgar.py | `terms_from`, `terms`, `forms`, `days` |
| `academic` | academic.py | `provider` (arxiv/openalex/pubmed/biorxiv/semantic_scholar) + its params |
| `gov` | gov.py | `provider` (federal_register/openfda/congress) + its params |

---

## E. CSV / TSV download

```yaml
- id: netflix_top10
  type: csv
  tier: FEED
  title_is_term: true
  dedupe: id
  schedule: "daily 12:00"
  url: https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv
  params:
    latest_by: week                          # keep only the newest week's rows
    where: { category: "Films (English)" }   # keep matching rows (value or list)
    mapping:
      native_id: "{week}:{category}:{show_title}"   # {column} templates work in every field
      title: show_title                             # a plain column name
      published_at: week
      metrics.views: weekly_views                   # "1,200" -> 1200
```

`.gz` files are unpacked automatically. The delimiter is a tab for `.tsv` and a comma
otherwise, or set `delimiter`.

## F. Web page (scrape)

Only for public pages with no API, after reading the site's terms.
`pip install -e ".[sources]"` adds the HTML parser.

```yaml
- id: some_ranking_page
  type: scrape
  enabled: false                 # turn on only after checking the site's terms
  tier: SCRAPE
  dedupe: id
  schedule: "daily 10:00"
  rate_limit: { per_minute: 2 }
  url: https://example.com/ranking
  params:
    item: "li.entry"             # CSS selector: one element per item
    title: "h3"                  # text inside the item
    link: "a@href"               # attribute after @ (relative links resolved)
    text: "p.summary"
    metrics: { score: "span.points" }   # first number in the text; 1.2k -> 1200
    id_per: day
```

robots.txt is checked before every fetch, and a disallowed page is never requested.
Test with `trend validate -s some_ranking_page --all`.

## D. Write a collector

Create `trending_agent/collectors/my_source.py`:

```python
"""
trending_agent/collectors/my_source.py

What it is, tier, key, limits.

    - id: my_source
      type: my_source
      schedule: "every 1h"
      auth_env: [MY_API_KEY]
      params:
        limit: 50
"""
from __future__ import annotations

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc


@register("my_source")
class MySourceCollector(BaseCollector):
    def fetch(self) -> list[Signal]:
        data = self.get_json("https://api.example.com/trending",
                             params={"limit": self.params.get("limit", 50),
                                     "key": self.key("MY_API_KEY")})
        out = []
        for rank, item in enumerate(data.get("items", []), start=1):
            out.append(self.signal(
                native_id=str(item["id"]),          # stable id from the source
                url=item.get("url", ""),
                title=item.get("name", ""),
                text=item.get("summary", ""),
                published_at=to_utc(item.get("created")),
                metrics={"views": item.get("views", 0), "rank": rank},
            ))
        return out
```

The file is found automatically: no other registration is needed.

**What the base class gives you:**

| Method | Does |
|---|---|
| `self.get(url, **kw)`, `self.get_json(...)`, `self.post_json(...)` | Rate-limited, retried requests with the project User-Agent. They raise on 4xx/5xx |
| `self.signal(native_id, url, **fields)` | Builds a Signal with source, category, region and lang filled in |
| `self.params` | The entry's `params:` |
| `self.cfg` | The whole entry |
| `self.key("NAME")` | A key from `.env` |
| `self.log` | Logger for this source |
| `self.settings` | Global settings |
| `self.kv_get(key)`, `self.kv_set(key, value)` | Small persistent store (cursors, previous counts), scoped to the source |
| `self.watchlist("terms")` | A list from `config/watchlists.yaml` |
| `self.today()` | Today's UTC date as text, for daily ids |

**Rules:**

- `fetch()` may raise. `run()` catches it and records the error, so the run never crashes.
- Missing keys are handled before `fetch()` is called (the source is shown as skipped).
- **One feed failing inside a multi-feed collector** shouldn't fail the source: catch the error,
  log it, and continue.
- **`native_id` must be stable** for the same item. For daily snapshots, include the date and use
  `dedupe: id`.
- **Don't truncate or clean text yourself.** The pipeline normalizes, detects language, filters spam,
  removes duplicates and extracts terms.
- **Keep state** (cursors, last-seen values) with `self.kv_get/kv_set`. See `telegram.py` (last
  message id) and `package_registries.py` (previous count for growth).
- **Streaming sources** (websockets) sample for a fixed time per run. See
  `bluesky_firehose.py`, which keeps the stream reading in a `messages()` method so tests can replace it.

**Backfill support (optional):** add a plan function in `trending_agent/core/backfill.py`
that returns one step per day, and add the type to `SUPPORTED`.

---

## Tests

Tests never touch the network. They use the `router` fake server from `tests/conftest.py`.

1. **Record a fixture.** Save a real response to `tests/fixtures/my_source.json`.
   Trim it to 2–3 items and remove anything personal.
2. **Write the test:**

```python
def test_my_source(router, collect, fixture_json, env):
    env(MY_API_KEY="test")
    router.add(r"api\.example\.com/trending", json=fixture_json("my_source.json"))
    r = collect("my_source", category="social", auth_env=["MY_API_KEY"], params={"limit": 2})
    assert r.status == "ok" and r.count == 2
    assert r.signals[0].title == "Expected title"
    assert router.calls[0].url.params["key"] == "test"
```

3. Run `pytest -k my_source`, then the full `pytest`.

Useful fixtures: `router` (`add(pattern, json=/text=/content=/status=/handler=)`,
`count(pattern)`, `calls`), `collect(type, **cfg)`, `make_cfg`, `settings`,
`state`, `env`, `fixture_text`/`fixture_json`.

---

## Checking the result

```powershell
trend collect -s my_source -v          # fetched / new / spam / terms, plus debug log
trend sources --check                  # after a few runs
```

Look at the stored items and their top terms:

```powershell
python -c "import duckdb; c=duckdb.connect('data/db/trending.duckdb', read_only=True); print(c.sql(\"select title, left(text,80) from signals where source='my_source' limit 10\")); print(c.sql(\"select t.label, sum(o.count) n from term_obs o join terms t using(term_id) where o.source='my_source' and bucket_size='1d' group by 1 order by 2 desc limit 25\"))"
```

**Signs something's wrong:**

| Symptom | Likely cause | Fix |
|---|---|---|
| Fetched > 0, New = 0 every run | The same link every day | Daily `native_id` + `dedupe: id` |
| High Spam count | A rule hits normal content | Check which rule; adjust `blocklist.yaml` or the source's text |
| Top terms are junk or boilerplate | Footer text or site names | Add `strip_text` patterns or `ignore_terms` in `blocklist.yaml` |
| Terms = 0 | Empty titles/text, or `lang` wrong | Map more text; set or remove `lang` |
| `circuit_open` | 5 failures in a row | Fix the error shown in `trend sources --check` |

Remember the source only counts toward detection after **7 days** of data.
