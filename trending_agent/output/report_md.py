"""
trending_agent/output/report_md.py

Daily markdown report -> data/reports/YYYY-MM-DD.md

    from trending_agent.output.report_md import build_report, write_report
    path = write_report(db)                    # today, fresh detection, saved trends
    text = build_report(db, day=date(2026, 11, 20))   # re-run detection as of the end of that day

Sections:
  0. Briefing        analyst headline, summary and watch list (v0.2; LLM if running, else rules)
  1. Top trends      score, stage, outlook, categories, 7-day sparkline, score change vs yesterday
  2. Evidence        one line per trend + up to 3 links (summary line once the LLM step exists)
  3. New today       trends first seen in the last 24 hours
     Breaking now    terms accelerating in the last 6 hours (v0.2)
  4. Watchlist movers  config/watchlists.yaml terms/brands, sorted by z-score
  5. Review          blank table for the daily precision review (docs/REVIEW_LOG.md)
  6. Source health   failed or empty sources in the last 24 hours
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from trending_agent.core.config import Settings, get_settings, load_yaml
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend
from trending_agent.detection.timeseries import load_series
from trending_agent.scoring.rank import pick_runner_ups, rank_trends

log = get_logger(__name__)

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

BARS = "▁▂▃▄▅▆▇█"
STAGE_ICON = {"rising": "▲", "emerging": "✦", "peaking": "●", "fading": "▼"}
OUTLOOK_ICON = {"accelerating": "⏫", "growing": "↗", "plateau": "→", "cooling": "↘"}


def outlook_text(t: Trend) -> str:
    fc = t.forecast or {}
    if not fc:
        return ""
    g = fc.get("growth_7d")
    pct = f" {g:+.0%}" if isinstance(g, (int, float)) and fc.get("basis") == "curve" else ""
    return f"{OUTLOOK_ICON.get(fc.get('outlook', ''), '')} {fc.get('outlook', '')}{pct}".strip()


def is_runner_up(t: Trend) -> bool:
    """Spiked but not confirmed across categories; only shown to fill a quiet day."""
    return bool((t.signals or {}).get("runner_up"))


def sparkline(values: list[float]) -> str:
    if not values:
        return ""
    hi = max(values)
    if hi <= 0:
        return BARS[0] * len(values)
    return "".join(BARS[min(int(v / hi * (len(BARS) - 1) + 0.5), len(BARS) - 1)] for v in values)


def _md(s: str) -> str:
    """Escape characters that break a markdown table cell."""
    return (s or "").replace("|", "\\|").replace("\n", " ").strip()


def _domain(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host.removeprefix("www.")


@dataclass
class Mover:
    label: str
    z: float | None                 # None = not enough history yet
    today: float                    # mentions so far today
    week_change: float | None       # this 7 days vs previous 7 days, as a fraction; None = no prior week
    spark: str


@dataclass
class ReportData:
    day: date
    as_of: datetime
    tz: str
    trends: list[Trend] = field(default_factory=list)
    new_today: list[Trend] = field(default_factory=list)
    movers: list[Mover] = field(default_factory=list)
    sparks: dict[str, str] = field(default_factory=dict)
    deltas: dict[str, float | None] = field(default_factory=dict)
    health: list[dict] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    series: dict[str, list[float]] = field(default_factory=dict)       # 14 complete days per trend (HTML charts)
    evidence: dict[str, list] = field(default_factory=dict)            # trend_id -> list[Evidence]
    why: dict[str, str] = field(default_factory=dict)                  # trend_id -> plain numbers line
    related: dict[str, list[str]] = field(default_factory=dict)        # trend_id -> folded-in term labels
    moods: dict[str, str] = field(default_factory=dict)                # trend_id -> positive/negative/... (if sentiment on)
    history_days: float = 0.0
    scanned: int = 0
    warming_up: int = 0
    provisional: int = 0                                               # trends on day-one baselines
    briefing: object | None = None                                     # intelligence.briefing.Briefing
    breakouts: list = field(default_factory=list)                      # detection.forecast.BreakoutTerm
    drafts: list = field(default_factory=list)                         # content.store.ContentItem for the day


# ------------------------------------------------------------------ gather --

def _watchlist() -> list[tuple[str, str]]:
    """(term_id, label) for every watchlist term and brand, after alias merging."""
    from trending_agent.extraction.canonicalize import Canonicalizer
    wl = load_yaml("watchlists", default={}) or {}
    canon = Canonicalizer()
    out: dict[str, str] = {}
    for group in ("terms", "brands"):
        for entry in wl.get(group, []) or []:
            name = entry.get("term") if isinstance(entry, dict) else entry
            hit = canon.canonical(str(name)) if name else None
            if hit:
                out.setdefault(hit[0], hit[1])
    return list(out.items())


def watchlist_movers(db: Database, as_of: datetime, z_baseline: int = 28) -> list[Mover]:
    """Watchlist terms with mentions, strongest spike first. z is None until 7 days of history exist."""
    from trending_agent.detection.engine import evaluate_term
    out = []
    for term_id, label in _watchlist():
        ev, series = evaluate_term(db, term_id, as_of, "1d", z_baseline)
        if not any(series):
            continue
        complete = series[:-1]
        this_week, last_week = sum(complete[-7:]), sum(complete[-14:-7])
        change = (this_week - last_week) / last_week if last_week else None
        out.append(Mover(label, round(ev.z, 1) if ev else None, series[-1],
                         change, sparkline(complete[-7:])))
    out.sort(key=lambda m: (m.z is None, -(m.z or 0), -m.today))
    return out


def _deltas(db: Database, trends: list[Trend], as_of: datetime) -> dict[str, float | None]:
    if not trends:
        return {}
    rows = db.query(
        "SELECT trend_id, arg_max(score, as_of) AS score FROM trend_history "
        "WHERE as_of <= ? AND as_of > ? AND list_contains(?, trend_id) GROUP BY trend_id",
        [as_of - timedelta(hours=20), as_of - timedelta(days=3), [t.trend_id for t in trends]])
    prev = {r["trend_id"]: r["score"] for r in rows}
    return {t.trend_id: (t.score - prev[t.trend_id]) if t.trend_id in prev else None for t in trends}


def gather(db: Database, day: date | None = None, top: int = 25, settings: Settings | None = None,
           save: bool = True, summarize: bool = True) -> ReportData:
    """Run detection as of now (or the end of `day`), and collect everything the report shows."""
    from trending_agent.detection.engine import detect
    from trending_agent.scoring.rank import save_trends

    settings = settings or get_settings()
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(UTC)
    today = now.astimezone(tz).date()
    day = day or today
    as_of = now if day >= today else datetime.combine(day, time(23, 59), tz).astimezone(UTC)
    past = day < today

    result = detect(db, settings, as_of=as_of)
    if save and not past and result.trends:
        save_trends(db, result.trends)
    min_score = float(getattr(settings, "report_min_score", 0) or 0)
    trends = rank_trends(result.trends, n=top, min_score=min_score)
    floor = min(top, int(getattr(settings, "min_trends", 0) or 0))
    if len(trends) < floor and result.runner_ups:
        # quiet day: fill up with the strongest spikes that are only in one category so far (◇)
        trends += pick_runner_ups(result.runner_ups, floor - len(trends), taken=trends)
    data = ReportData(day=day, as_of=as_of, tz=settings.timezone, trends=trends,
                      history_days=result.history_days, scanned=result.scanned, warming_up=result.warming_up,
                      provisional=sum(1 for t in trends if t.provisional))
    data.new_today = [t for t in rank_trends(result.trends) if t.first_seen >= as_of - timedelta(hours=24)][:10]
    if summarize and trends:
        from trending_agent.intelligence.summarize import summarize_trends
        summarize_trends(db, trends, limit=top, llm=not past, now=as_of)
    from trending_agent.clustering.cluster import related_labels
    from trending_agent.extraction.sentiment import mood
    from trending_agent.intelligence.explain import evidence, why
    for t in trends + data.new_today:
        if t.trend_id not in data.series:
            data.series[t.trend_id] = load_series(db, t.trend_id, "1d", buckets=15, end=as_of)[:-1]
            data.sparks[t.trend_id] = sparkline(data.series[t.trend_id][-7:])
    for t in trends:
        data.evidence[t.trend_id] = evidence(db, t, limit=5, now=as_of)
        data.why[t.trend_id] = why(db, t, now=as_of)
        data.related[t.trend_id] = related_labels(db, t)
        m = mood(e.sentiment for e in data.evidence[t.trend_id])
        if m:
            data.moods[t.trend_id] = m
    data.deltas = _deltas(db, trends, as_of)
    data.movers = watchlist_movers(db, as_of, settings.thresholds.baseline_buckets)
    try:
        from trending_agent.detection.forecast import find_breakouts
        from trending_agent.scoring.score import load_scoring
        bo = load_scoring().detection.breakout
        if bo.enabled:
            taken = {x for t in result.trends for x in (t.terms or [t.trend_id])}
            data.breakouts = find_breakouts(db, as_of, bo, exclude=taken)
    except Exception:
        log.warning("breaking-now section skipped", exc_info=True)
        data.breakouts = []
    from trending_agent.intelligence.llm_client import llm_settings
    if summarize and trends and llm_settings(settings).get("briefing", True):
        from trending_agent.intelligence.briefing import build_briefing
        confirmed = [t for t in trends if not is_runner_up(t)]      # runner-ups didn't pass; keep them out
        data.briefing = build_briefing(db, confirmed or trends, day=day, llm=not past, now=as_of)
    if not past:
        from trending_agent.monitoring.source_health import source_health
        data.health = [{"source": h.source, "last_status": h.state if h.state in ("failing", "stale", "paused")
                        else (h.last_status or h.state), "last_error": h.problem or h.last_error,
                        "new_signals": h.new_total} for h in source_health(db, days=1)
                       if h.enabled and h.state not in ("skipped", "never_run")]
    try:
        from trending_agent.content.store import list_items
        data.drafts = list_items(db, day=day)
    except Exception:
        log.debug("drafts not loaded", exc_info=True)
    data.stats = {"signals_24h": db.scalar("SELECT count(*) FROM signals WHERE fetched_at > ? AND fetched_at <= ?",
                                           [as_of - timedelta(hours=24), as_of]),
                  "sources_24h": db.scalar("SELECT count(DISTINCT source) FROM signals WHERE fetched_at > ? "
                                           "AND fetched_at <= ?", [as_of - timedelta(hours=24), as_of])}
    return data


# ------------------------------------------------------------------ render --

def render(d: ReportData, alert_z: float = 4.0) -> str:
    local = d.as_of.astimezone(ZoneInfo(d.tz))
    L: list[str] = [
        f"# Trend report — {d.day:%A, %B %d, %Y}",
        "",
        f"Generated {local:%Y-%m-%d %H:%M} ({d.tz}) · {d.stats.get('signals_24h', 0):,} signals from "
        f"{d.stats.get('sources_24h', 0)} sources in the last 24 h · {d.history_days:.0f} days of history",
        "",
    ]
    if d.warming_up and d.history_days < 7:
        L += [f"> **Warming up:** {d.warming_up} of {d.scanned} active terms don't have 7 days of history yet, "
              "so few trends can be judged. Run `trend backfill` and keep collecting."
              + (f" {d.provisional} trend(s) below were found on day-one baselines (◌)." if d.provisional else ""),
              ""]

    # 0. briefing
    b = d.briefing
    if b is not None and getattr(b, "notes", None):
        L += ["## Briefing", ""]
        if b.headline:
            L += [f"**{_md(b.headline)}**", ""]
        if b.summary:
            L += [_md(b.summary), ""]
        if b.watch:
            L += ["**Watch:** " + " · ".join(_md(w) for w in b.watch), ""]
        for n in b.notes[:5]:
            bits = [x for x in (n.why_now, f"Angle: {n.angle}" if n.angle else "",
                                f"Next: {n.watch_next}" if n.watch_next else "") if x]
            L.append(f"- **{_md(n.label)}** ({n.confidence}) — {_md(' · '.join(bits))}")
        L += ["", f"_Full notes: {d.day:%Y-%m-%d}.brief.md_", ""]

    # 1. top trends
    L += [f"## Top trends ({len(d.trends)})", ""]
    if d.trends:
        L += ["| # | Trend | Score | Δ | Stage | Outlook | Categories | 7 days | Top sources |",
              "|--:|---|--:|--:|---|---|---|---|---|"]
        for i, t in enumerate(d.trends, 1):
            delta = d.deltas.get(t.trend_id)
            dtxt = "new" if delta is None else f"{delta:+.0f}"
            mark = (" ◌" if t.provisional else "") + (" ◇" if is_runner_up(t) else "")
            L.append(f"| {i} | **{_md(t.label)}**{mark} | {t.score:.0f} | {dtxt} | "
                     f"{STAGE_ICON.get(t.lifecycle_stage, '')} {t.lifecycle_stage} | {outlook_text(t)} | "
                     f"{', '.join(t.categories)} | "
                     f"`{d.sparks.get(t.trend_id, '')}` | {_md(', '.join(t.sources[:3]))} |")
        if d.provisional:
            L.append("\n_◌ = day-one baseline: judged against comparable sources while this source's own "
                     "history fills in._")
        if any(is_runner_up(t) for t in d.trends):
            L.append("\n_◇ = runner-up: a real spike, but in one category so far (not yet confirmed across "
                     f"categories). Shown so the report always lists at least {len(d.trends)} trends._")
        L.append("")

        # 2. evidence
        L += ["## Evidence", ""]
        for i, t in enumerate(d.trends, 1):
            summary = f" — {_md(t.summary)}" if t.summary else ""
            L.append(f"{i}. **{_md(t.label)}**{summary}")
            extra = [d.why.get(t.trend_id) or f"z {t.max_z:.1f}"]
            if d.related.get(t.trend_id):
                extra.append("also: " + ", ".join(d.related[t.trend_id][:6]))
            if t.regions and t.regions != ["global"]:
                extra.append("regions: " + ", ".join(t.regions))
            if d.moods.get(t.trend_id):
                extra.append(f"mood: {d.moods[t.trend_id]}")
            L.append(f"   _{_md(' · '.join(extra))}_")
            items = d.evidence.get(t.trend_id)
            if items:
                for e in items[:3]:
                    label = _md(e.title[:110]) or _domain(e.url)
                    src = e.source.removeprefix("rss_")
                    L.append(f"   - [{label}]({e.url}) — {src}" if e.url else f"   - {label} — {src}")
            else:
                for u in t.evidence_urls[:3]:
                    L.append(f"   - [{_domain(u)}]({u})")
        L.append("")
    else:
        L += ["_No trends passed the spike and cross-category tests today._", ""]

    # 3. new today
    L += ["## New today", ""]
    if d.new_today:
        for t in d.new_today:
            L.append(f"- **{_md(t.label)}** ({t.score:.0f}, {t.lifecycle_stage}) — {', '.join(t.categories)}")
    else:
        L.append("_Nothing new in the last 24 hours._")
    L.append("")

    # 3b. breaking now
    if d.breakouts:
        L += ["## Breaking now (last 6 h)", "",
              "| Term | Mentions | vs expected | Sources | Categories |", "|---|--:|--:|--:|---|"]
        for x in d.breakouts[:10]:
            L.append(f"| {_md(x.label)} | {x.recent:.0f} | {x.ratio:.1f}x | {len(x.sources)} | "
                     f"{', '.join(x.categories)} |")
        L.append("")

    # 3c. content drafts
    if d.drafts:
        from trending_agent.content.report_hook import drafts_markdown
        L += drafts_markdown(d.drafts, d.day)

    # 4. watchlist
    L += ["## Watchlist movers", ""]
    if d.movers:
        L += ["| Term | z | Today (UTC) | 7 d vs prior 7 d | 7 days |", "|---|--:|--:|--:|---|"]
        for m in d.movers[:15]:
            flag = " 🔔" if m.z is not None and m.z >= alert_z else ""
            z = "—" if m.z is None else f"{m.z:.1f}"
            wk = "—" if m.week_change is None else f"{m.week_change:+.0%}"
            L.append(f"| {_md(m.label)}{flag} | {z} | {m.today:.0f} | {wk} | `{m.spark}` |")
        quiet = len(d.movers) - min(len(d.movers), 15)
        if quiet:
            L.append(f"\n_{quiet} more watchlist terms with mentions; edit config/watchlists.yaml to change the list._")
    else:
        L.append("_No watchlist terms mentioned yet._")
    L.append("")

    # 5. review
    if d.trends:
        L += ["## Review", "",
              "Copy into docs/REVIEW_LOG.md. Real = a genuine, rising topic (not noise, not a stale story).", "",
              "| # | Trend | Real? (y/n) | Seen elsewhere first? | Acted on? | Notes |", "|--:|---|---|---|---|---|"]
        L += [f"| {i} | {_md(t.label)} |  |  |  |  |" for i, t in enumerate(d.trends, 1)]
        L.append("")

    # 6. health
    if d.health:
        bad = [h for h in d.health if h["last_status"] not in ("ok", "skipped")]
        empty = [h for h in d.health if h["last_status"] == "ok" and not h["new_signals"]]
        L += ["## Source health (24 h)", ""]
        if not bad and not empty:
            L.append(f"All {len(d.health)} sources OK.")
        for h in bad:
            L.append(f"- ❌ **{h['source']}** {h['last_status']}: {_md((h['last_error'] or '')[:120])}")
        for h in empty:
            L.append(f"- ⚠️ **{h['source']}** ran but stored nothing new")
        L.append("")
    return "\n".join(L).rstrip() + "\n"


def build_report(db: Database, day: date | None = None, top: int = 25, settings: Settings | None = None,
                 save: bool = True) -> str:
    settings = settings or get_settings()
    return render(gather(db, day, top, settings, save), settings.thresholds.alert_watchlist_z)


def write_report(db: Database, day: date | None = None, top: int = 25, settings: Settings | None = None,
                 save: bool = True, data: ReportData | None = None) -> Path:
    settings = settings or get_settings()
    data = data or gather(db, day, top, settings, save)
    path = Path(settings.paths.reports_dir) / f"{data.day:%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(data, settings.thresholds.alert_watchlist_z), encoding="utf-8")
    return path


def write_reports(db: Database, day: date | None = None, top: int = 25, settings: Settings | None = None,
                  html: bool = True, save: bool = True) -> tuple[list[Path], ReportData]:
    """Markdown (and HTML) from one detection pass. Returns (paths, data)."""
    settings = settings or get_settings()
    data = gather(db, day, top, settings, save)
    paths = [write_report(db, settings=settings, data=data)]
    if data.briefing is not None and getattr(data.briefing, "notes", None):
        bpath = Path(settings.paths.reports_dir) / f"{data.day:%Y-%m-%d}.brief.md"
        bpath.write_text(data.briefing.markdown(), encoding="utf-8")
        paths.append(bpath)
    if html:
        from trending_agent.output.report_html import write_html
        paths.append(write_html(db, settings=settings, data=data))
    return paths, data
