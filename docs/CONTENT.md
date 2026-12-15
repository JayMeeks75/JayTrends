# Content from trends (v0.3)

Uncle Jay Knows drafts posts, articles and scripts from the day's best trends. You review them, and
only drafts you approve get published.

```
report (07:00) → pick trends → fact pack → drafts (local LLM) → checks → you review → publish → engagement
```

## Daily use

| Step | Command | Where |
|---|---|---|
| Drafts are made at 07:15 by `trend run` (or by hand) | `trend content` | `data/content/<day>/` |
| See them | `trend content list` · `trend content show <id>` | dashboard → **Content** (`/content`) |
| Edit | open the `.md` file, or edit in the Content page | |
| Approve / reject | `trend content approve <id>` · `trend content reject <id>` | Content page buttons |
| Check what each channel gets | `trend content preview <id>` | Content page |
| Publish | `trend content publish <id>` | terminal only |
| Engagement | `trend content metrics` (06:30 by `trend run`) · `trend content stats` | |

Other options: `trend content make --dry-run` (what would be drafted), `--trend "NBA Cup"` (one trend,
skipping the filters), `--format thread,blog`, `--force` (redo today's drafts), `--no-llm`.

## Which trends get content

These are set in `config/content.yaml`:

- Confirmed trends only. Runner-ups (◇) never get content.
- Score at least `min_score` (40).
- Outlook **growing** or **accelerating**. Content that lands after the peak is wasted.
- No day-one (◌) trends unless `allow_provisional: true`.
- Nothing on the blocklist or with a `blocked_topics` word (deaths, crashes, lawsuits …) in its
  name or headlines.
- No new content for a trend that had some in the last `cooldown_days` (7).
- At most `max_per_day` (3) trends and `max_formats_per_trend` (2) formats each.

The briefing gives each trend an angle (search, news, conversation, policy …), and `angle_formats`
turns that angle into formats. With `prefer_performance: true`, after 3+ measured posts per format
for an angle, the format with the most engagement comes first.

## Formats

| Format | What you get | Published to |
|---|---|---|
| thread | 3–5 posts of ≤ 300 characters | Bluesky, Mastodon |
| blog | 600–900 words: summary, What is happening, Why now, Who should care, What to watch next | WordPress (as a WP draft) |
| youtube | 3 title options, outline, 2,000–3,500-word script | file only |
| short | 45-second vertical script with a hook | file only |
| newsletter | 120–180-word item + "Why it matters" | Discord webhook |

## Checks (every draft, every edit)

The LLM only sees the **fact pack**: the briefing note, the day's numbers and up to 8 headlines,
numbered `[1]`… Then the guard checks the draft:

| Check | Fails when |
|---|---|
| citations | it cites a source that doesn't exist, or none at all |
| links | it has a URL that isn't one of the sources |
| numbers | it uses a number that isn't in the facts or headlines |
| copying | 8+ words in a row (or a whole 6+ word headline) are copied from a headline |
| length | it's outside the format's length (minimums apply to LLM drafts only) |
| repeat | it's nearly the same as a draft from the last 30 days |
| tone, fill_in | warnings only: hype words, `[FILL IN]` spots left |

If an LLM draft fails, the LLM gets one chance to fix it with the problems listed. A draft that
still fails is saved as `needs_fix` with the reasons. `approve --force` overrides that. Drafts with
`[FILL IN]` spots can't be published.

Without a running LLM, drafts are short skeletons built from the fact pack, with `[FILL IN]` spots
to complete.

## Publishing setup

1. Put the keys in `.env` (see `.env.example`):
   - Bluesky: `BLUESKY_HANDLE`, `BLUESKY_APP_PASSWORD` (Settings → Privacy and security → App passwords)
   - Mastodon: `MASTODON_URL`, `MASTODON_TOKEN` (Preferences → Development → New application, `write:statuses`)
   - WordPress: `WP_URL`, `WP_USER`, `WP_APP_PASSWORD` (Users → Profile → Application passwords)
   - Discord: `DISCORD_WEBHOOK_URL` (the same one alerts use)
2. Turn the channel on in `config/content.yaml` → `publish:`.
3. Run `trend content preview <id>`, then `trend content publish <id>`.

On Bluesky, `[n]` becomes a clickable `↗domain` link and hashtags are added to the last post. On
Mastodon, `[n]` becomes the full URL (Mastodon counts each link as 23 characters). WordPress posts
go in as WP drafts unless you set `status: publish`.

Posting is never retried automatically. If a thread fails partway, the posts that went out are
recorded and nothing is re-sent. Finish it by hand. Publishing a draft marks that trend
**Acted on = y** in the review log, with the post's link, which feeds the decision gate.
