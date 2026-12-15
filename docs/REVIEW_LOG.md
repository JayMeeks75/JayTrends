# Review Log

Daily check of the top 25 trends. This log decides whether Uncle Jay Knows is worth
paying for more sources (decision gate, about 6 weeks after collection starts).

## How to review (10 minutes a day)

1. Open today's report: `data/reports/YYYY-MM-DD.md` (written at 07:00 by `trend run`,
   or run `trend report`).
2. Copy its **Review** table below under today's date.
3. Fill in each row:
   - **Real?** `y` if it's a genuine topic gaining attention (not noise, a bot, a
     stale story, or a generic word). `n` otherwise.
   - **Seen elsewhere first?** `n` if this is the first place you saw it, `y` if
     you already knew from news/social. A `n` on a real trend means a lead.
   - **Acted on?** `y` if you did something with it (content, a purchase, a post,
     a conversation, a stock watch).
   - **Notes:** anything useful, e.g. "sports result", "alias of #4" or "should be
     on blocklist".
4. Every Sunday, fill in the weekly summary.
5. Fix noise as you go: add junk terms to `ignore_terms` in `config/blocklist.yaml`
   and duplicates to `config/aliases.yaml`.

## Follow-ups (growth check)

Two weeks after a real trend first appears, look it up again with `trend report --date YYYY-MM-DD` or the
latest report. Mark it in the weekly summary as **still growing** if it is still listed
(rising/peaking) or its mentions are higher than when you first logged it.

## Decision gate

| Question | Pass mark | Result |
|---|---|---|
| Share of top 25 that are real (average of the last 2 weeks) | ≥ 70% | |
| Average lead time on real trends you hadn't seen elsewhere | ≥ 3 days | |
| Real trends still growing 2+ weeks later | ≥ 40% | |
| Trends you acted on | some, with results | |

**Decision:** ________ (invest in paid sources / keep free / stop)

---

## Weekly summary

| Week of | Days reviewed | Real (avg %) | Leads (n) | Avg lead (days) | Still growing at 2 wk | Acted on | Noise fixed |
|---|--:|--:|--:|--:|--:|--:|---|
| | | | | | | | |

---

## Daily log

### YYYY-MM-DD

| # | Trend | Real? (y/n) | Seen elsewhere first? | Acted on? | Notes |
|--:|---|---|---|---|---|
| 1 | | | | | |

Real: __ / 25 · Leads: __ · Acted: __

---

<!-- trend:auto:start -->

## Auto: decision gate (from the dashboard reviews)

| Question | Pass mark | Result |
|---|---|---|
| Share of top trends that are real (last 2 weeks) | ≥ 70% | — |
| Average lead time on real trends you hadn't seen | ≥ 3 days | — |
| Real trends still growing 2+ weeks later | ≥ 40% | — |
| Trends you acted on | some | 1 |

_1 days reviewed, 0 trends judged, 0 leads._

### Weekly summary (auto)

| Week of | Days reviewed | Real (avg %) | Leads | Acted on |
|---|--:|--:|--:|--:|
| 2026-11-23 | 1 | — | 0 | 1 |

### Daily log (auto)

#### 2026-11-28

| # | Trend | Real? (y/n) | Seen elsewhere first? | Acted on? | Notes |
|--:|---|---|---|---|---|
|  | NBA Cup |  |  | y | content: blog https://blog.example/?p=77; content: newsletter |

Real: 0 / 1 · Leads: 0 · Acted: 1

<!-- trend:auto:end -->
