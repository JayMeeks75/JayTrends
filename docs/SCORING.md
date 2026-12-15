# Scoring

How a term becomes a trend, and how its 0–100 score and life stage are computed.
Code: `trending_agent/detection/` and `trending_agent/scoring/`.
Settings: `config/settings.yaml → thresholds` and `config/scoring.yaml`.

---

## 1. From items to counts

Each collected item (article, post, search, repo, video) is turned into **terms**:

| Kind | Weight |
|---|---|
| Entity (person, company, product, place, event) | 1.0 |
| Topic (title is the subject: Wikipedia, Google Trends, GitHub) | 1.0 |
| Hashtag / cashtag | 0.8 |
| Keyword | 0.5 |

- A term counts **once per item**, and an item keeps at most 15 terms.
- Spellings are merged (`aliases.yaml`, watchlist aliases, and "GPT-5"/"GPT5"/"gpt 5").
- Ignored terms (`blocklist.yaml → ignore_terms`) are dropped.

Counts are stored per **term × source × hour** and **term × source × day**. Two numbers are kept:

| Number | Meaning | Used for |
|---|---|---|
| `count` | Items that mention the term | Detection |
| `weighted_count` | Sum of term weight × source weight | Kept for later use |

An item is counted at its **published** time if that's within 48 hours of collection,
otherwise at collection time (old items resurfacing count as "now").

---

## 2. Which terms are looked at

Detection runs on **daily** buckets (`scoring.yaml → detection.sizes: ["1d"]`; add
`"1h"` for faster but noisier detection with a 24-hour history requirement).

A term is scanned when it has at least `min_count` (5) mentions in the window and could
reach 5 mentions today. Today's count is projected to a full day (capped at 4×).

---

## 3. Spike test (robust z-score)

For each term, using its total across sources:

```
history  = the 28 complete days before yesterday       (thresholds.baseline_buckets)
baseline = median(history)
MAD      = median(|x − baseline|) over history
spread   = max(MAD, 1)
z        = (current − baseline) / (1.4826 × spread)
```

**`current`** is the larger of:
- **yesterday's** full count
- **today's count projected to a full day**, once at least 25% of the day has passed:
  `today / fraction_elapsed`, at most 4× today (`projection_min_fraction`,
  `projection_max_factor`)

**Why median and MAD instead of mean and standard deviation?**
- One earlier spike can't inflate the baseline and hide the next one.
- The 1.4826 factor makes MAD comparable to a standard deviation.
- The spread is never below 1, so a term that's usually 0 needs real volume to spike.

**A candidate needs both** `z ≥ thresholds.z_min` (3.0) and `current ≥ thresholds.min_count` (5).

### History rules

- A term needs **7 days** of history (`detection.min_history_buckets: {1d: 7}`),
  otherwise it is counted as *waiting for history*.
- **Mature sources only.** A source joins a term's z-score only after the source itself
  has 7 days of data. Example: Hacker News has 30 days (backfilled) and Bluesky
  started yesterday. Bluesky's mentions don't count yet, so a new feed can't
  turn every term it carries into a fake spike.

---

## 4. New-term rule

A term with **no history at all** can still qualify when:

- it was first seen within the last **24 hours** (`emergence.window_hours`)
- it appears in **3+ different sources** (`thresholds.new_term_min_sources`)
- it has 5+ mentions in total
- the sources counted have been running for **3+ days** (`emergence.warmup_days`)

The rule is off until the database holds 3 days of data, because on day one every term is "new".

---

## 5. Cross-category confirmation

A candidate becomes a trend only if **2 or more source categories** each show it
(`detection.confirm.min_categories`).

Categories are: search, social, news, developer, commerce, charts, academic,
finance, government, jobs_economy, local_events, reviews.

A category "shows" the term when that category's own series:
- has **z ≥ 2.0** against its own baseline (`confirm.category_z_min`, softer than the main test)
- has **2+ mentions** now (`confirm.category_min_count`)

Terms that fail are counted as *dropped (one category only)* in `trend detect`.
Set `min_categories: 1` to keep single-category trends (more noise).

---

## 6. Velocity and acceleration

On the term's daily series (projected today included):

```
smoothed     = EWMA(series, alpha = 0.5)                 (detection.ewma_alpha)
velocity     = least-squares slope of the last 6 smoothed values   (detection.velocity_window)
acceleration = velocity now − velocity 3 days ago
```

Velocity is in mentions per day. Two relative versions are used:

| Version | Formula | Used for |
|---|---|---|
| **Relative to baseline** | velocity ÷ max(baseline, 1) | The score |
| **Relative to level** | velocity ÷ current smoothed level | The life stage |

---

## 7. Life stage

Checked in this order:

| Stage | Rule |
|---|---|
| ▼ **fading** | Smoothed level fell 3+ days in a row (`detection.fade_buckets`) |
| ▲ **rising** | Climbing (relative velocity > 5%), acceleration ≥ 0, and 3+ categories |
| ✦ **emerging** | Climbing with fewer than 3 categories |
| ● **peaking** | Climbing but slowing with 3+ categories; **or** flat (within ±5%, `flat_velocity`) while z ≥ 3 or brand new; **or** falling for under 3 days while z ≥ 3 |
| ▼ **fading** | Otherwise: flat or falling with z back below 3 |

A trend can be "fading" on its first day if it was already past its peak when it qualified.

---

## 8. Score (0–100)

Seven inputs, each scaled to 0–1:

| Input | Weight | Scaled as | Meaning |
|---|--:|---|---|
| Spike strength | 0.30 | `min(z / 12, 1)` (`scale.z_cap`) | How far above normal |
| Velocity | 0.20 | `tanh(rel_velocity / 2)`, negatives → 0 (`scale.velocity_scale`) | How fast it's climbing vs its baseline |
| Cross-source | 0.25 | `min(categories, 5) / 5` (`scale.categories_cap`) | How many kinds of sources show it |
| Engagement | 0.10 | Average percentile of its items' views/points/stars/likes **within each source** over 7 days (0.5 if unknown) | Are the items about it popular? |
| Novelty | 0.10 | 1 if first seen less than 7 days ago, else 0 (`scale.novelty_days`) | Is it new? |
| Source quality | 0.05 | Mention-weighted average of source quality (below) | How trustworthy are the sources carrying it? |
| Concentration penalty | −0.20 | 0 when spread out; up to 1 when one source has nearly all mentions | Is it one feed shouting? |

```
x     = 0.30·z + 0.20·velocity + 0.25·cross_source + 0.10·engagement
      + 0.10·novelty + 0.05·source_quality − 0.20·penalty
score = 100 × sigmoid( k × (x − mid) )         k = 8 (scale.sigmoid_k), mid = 0.45 (scale.sigmoid_mid)
```

- `mid` is the x value that scores 50.
- A higher `k` spreads scores further apart, and a lower `k` bunches them toward 50.

### Concentration penalty

```
share   = mentions from the biggest source ÷ all mentions (last 3 days)
penalty = clamp((share − 0.6) / 0.4, 0, 1)
          × 1.0 if the term is in 1–2 sources, × 0.5 if in 3+
```

### Novelty age

Novelty age is counted from the term's first appearance. A term whose sources were only just added
isn't treated as new until those sources have enough history to know.

### Source quality

`scoring.yaml → source_quality`. A per-source value beats a per-category value, which beats the default.

| Category | Quality |
|---|--:|
| search, government | 1.0 |
| news, developer, academic, finance, jobs_economy | 0.9 |
| charts, commerce, local_events | 0.8 |
| social, reviews | 0.7 |
| default | 0.7 |

Example: `by_source: { reddit_news: 0.8, rss_fox_news: 0.6 }`.

### Worked example

A term at z = 8, climbing 1.2× its baseline per day, in 3 categories, average
engagement, first seen 2 days ago, news + social sources (quality ≈ 0.8), no
concentration:

```
z part        0.30 × 8/12            = 0.200
velocity      0.20 × tanh(1.2/2)     = 0.107
cross-source  0.25 × 3/5             = 0.150
engagement    0.10 × 0.5             = 0.050
novelty       0.10 × 1               = 0.100
quality       0.05 × 0.8             = 0.040
penalty      −0.20 × 0               = 0
x = 0.647  →  score = 100 × sigmoid(8 × (0.647 − 0.45)) ≈ 83
```

| Score | Reads as |
|---|---|
| 80+ | Strong, confirmed, fast (the alert threshold in Week 7) |
| 50–80 | Solid trend |
| under 40 | Weak, single-day or concentrated |

---

## 9. Tracking, ranking and history

- **Ranking:** score, then z, then stage (rising before emerging, then peaking, then fading).
- **Tracking:** trends already found are re-scored for **14 days** (`detection.tracked_days`),
  even after dropping below the spike test, so you see them peak and fade. Their
  `last_seen` stops moving once they stop qualifying, and they expire 14 days after that.
- **History:** every save adds a snapshot to `trend_history`. The report's Δ column is the change
  from the latest snapshot 20–72 hours earlier.
- **Evidence:** links come from recent sample items, one per source first, up to 5.
- **Regions:** taken from those items.

---

## 10. Grouping, summaries and alerts

After scoring, trends that are the same story are grouped
(`trending_agent/clustering/`, `settings.yaml → clustering`):

- **Related** = one's name in at least 50% of the other's recent items (co-mention), or
  their names + headlines are close in vector space. The built-in text hashing uses a
  0.45 cosine threshold; sentence-transformers uses 0.6.
- **Average linkage:** a trend joins a group only if it's related to the group as a whole.
  At most 6 per group.
- **The lead** is the highest-scoring member. It keeps its score, takes the highest z,
  the earliest first-seen date and the union of sources, categories, regions and links.
  The others become its `terms` and show as "also: …".

**Summaries** (`intelligence/summarize.py`) don't change scores: they only describe.
**Alerts** fire for trends at or above `thresholds.alert_score` (80) that aren't fading.

## 10b. Day-one detection, forecast and breakouts (v0.2)

### Day-one detection (`detection/coldstart.py`)

The spike test needs 7 days of a source's **own** history. Until then, a term is judged on
its **share of voice**:

```
expected mentions on source s (last 24 h) = p(t, s) × all term mentions on s in the last 24 h
p(t, s) = (own count of t on s + k · p_borrowed) / (own mass of s + k)        k = prior_mass (20,000)
p_borrowed = t's share on mature sources of the same category (shrunk to all mature sources),
             mixed (geometric mean) with general word frequency when `wordfreq` is installed
surprise z = 2 · (√(O + 3/8) − √(E + 3/8)) / overdispersion                    (Anscombe, Poisson)
```

A term qualifies when, over the last 24 h: z ≥ 4, O/E ≥ 4, O ≥ 6, on ≥ 3 sources, and
surprising (z ≥ 2.5, ≥ 2 mentions) in ≥ 2 categories. Its score is multiplied by 0.85 and it
is marked **provisional** (◌ / "day-one"). As a source builds its own history its own rate
outweighs the borrowed one automatically; after 7 days the normal spike test takes over.

Word frequency is what stops everyday words from looking new: "police" is common in English,
so a news feed full of it is not surprising; "Bronson Reed" is not, so 36 mentions across 11
sources is.

### Forecast (`detection/forecast.py`)

| Field | How |
|---|---|
| `outlook` | accelerating / growing / plateau / cooling, from the curve slope, momentum and growth |
| `growth_7d` | expected mentions next 7 days vs the last 7 days (curve basis only) |
| `next_days` | damped Holt trend on log(1 + mentions/day), sources collected for 7+ days only, scaled to all sources |
| `momentum` | the term's share of each source, last 6 h vs the 42 h before (only sources already running) |
| `confidence` | days of history, categories, curve fit; low on day one |
| `basis` | `curve` (3+ days), `momentum` (day one) or `too early` |

**Spread path**: the order in which categories first carried the trend in the last 14 days.
`lead_signal` is set when it started in developer / academic / finance / government / commerce /
jobs sources and only later reached news.

### Breaking now

Share-of-voice again, hourly: a term's mentions in the last 6 h vs what its share over the
42 h before predicts, per source, only for sources running for 21+ of those hours.
Listed when ≥ 6 mentions, ≥ 3 sources, ≥ 3× expected and z ≥ 3 (`scoring.yaml → detection.breakout`).

## 11. Tuning

| Want | Change |
|---|---|
| More trends (noisier) | `thresholds.z_min: 2.5`, or `confirm.min_categories: 1` |
| Fewer, stronger trends | `thresholds.z_min: 4`, `thresholds.min_count: 10` |
| Faster reaction | `detection.sizes: ["1d", "1h"]` |
| Scores less bunched | raise `scale.sigmoid_k` |
| Trust a source more or less | `source_quality.by_source`, or the source's `weight:` |
| Ignore a junk term | `blocklist.yaml → ignore_terms` |
| Merge duplicates | `aliases.yaml` (exact), or rely on grouping (same story) |
| Group less / more | `clustering.co_mention` up (0.6) / down (0.4); `clustering.enabled: false` |
| Fewer day-one trends | `coldstart.z_min: 5`, `coldstart.lift_min: 6`, or `wordfreq_mix: max` |
| No day-one trends (v0.1) | `coldstart.enabled: false` |
| More / fewer "Breaking now" | `breakout.ratio_min` down / up |

After changing settings, run `trend detect` (or restart `trend run`). Stored counts don't
change. Alias and blocklist changes apply to new data only.

**Compare before and after:**
1. Run `trend report --date <past day>` before the change and save a copy of the report.
2. Make the change.
3. Run the same command again and compare the two reports.

Past-date reports are not saved to the database.

## Runner-ups (v0.2.1)

The report always lists at least `min_trends` (settings.yaml, default 10). When fewer trends pass
the spike and cross-category tests, the gap is filled with **runner-ups (◇)**: terms that passed
the spike test but appeared in only one category. They score ×0.8, need at least two different
sources, and skip vague words (`CA`, `theory`) and fragments of a trend already listed. Runner-ups
are not saved as trends, not re-scored later, and not covered by the briefing. Set
`min_trends: 0` to turn this off.
