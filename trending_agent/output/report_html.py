"""
trending_agent/output/report_html.py

The daily report as one self-contained HTML file (no internet needed to view it):
data/reports/YYYY-MM-DD.html. Same content as the markdown report, plus 14-day charts,
clickable source links, a light/dark theme that follows your system, and a filter box.

    from trending_agent.output.report_html import write_html
    path = write_html(db)                       # today
    path = write_html(db, data=gathered)        # reuse report_md.gather() output

Open it by double-clicking; it works offline and can be emailed as an attachment.
"""
from __future__ import annotations

from datetime import date
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from trending_agent.core.config import Settings, get_settings
from trending_agent.output.report_md import ReportData, gather, outlook_text

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

STAGE = {"rising": ("▲", "rising"), "emerging": ("✦", "emerging"), "peaking": ("●", "peaking"), "fading": ("▼", "fading")}

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mute:#6b6b70;--line:#e4e4e0;--accent:#d9480f;--chip:#f0efe9;
--rising:#2f9e44;--emerging:#1971c2;--peaking:#e67700;--fading:#868e96}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1d1d20;--ink:#ececf1;--mute:#9a9aa3;--line:#2c2c31;
--chip:#26262b;--accent:#ff8a4c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,Segoe UI,
Roboto,Helvetica,Arial,sans-serif}main{max-width:980px;margin:0 auto;padding:28px 18px 60px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 12px;padding-bottom:6px;border-bottom:1px solid var(--line)}
.meta{color:var(--mute);font-size:13px}.warn{background:#fff4e6;color:#7a3e00;border-radius:8px;padding:10px 14px;margin:16px 0}
@media (prefers-color-scheme:dark){.warn{background:#3a2a17;color:#ffd8a8}}
input#q{width:100%;padding:9px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink);
font-size:14px;margin:6px 0 14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:10px 0;
display:grid;grid-template-columns:44px 1fr 150px;gap:6px 14px;align-items:start}
.rank{font-size:20px;font-weight:700;color:var(--mute);text-align:right}
.score{display:inline-block;min-width:38px;text-align:center;font-weight:700;border-radius:6px;padding:1px 6px;color:#fff;
background:var(--accent);margin-right:8px}
.title{font-size:17px;font-weight:650}.stage{font-size:12px;font-weight:600;margin-left:6px}
.rising{color:var(--rising)}.emerging{color:var(--emerging)}.peaking{color:var(--peaking)}.fading{color:var(--fading)}
.summary{margin:4px 0 2px}.why{color:var(--mute);font-size:13px}.chips{margin-top:6px}
.chip{display:inline-block;background:var(--chip);border-radius:20px;padding:1px 9px;font-size:12px;margin:2px 4px 2px 0}
ul.ev{margin:8px 0 0;padding-left:18px;font-size:14px}ul.ev li{margin:2px 0}ul.ev .src{color:var(--mute);font-size:12px}
a{color:inherit;text-decoration-color:var(--line);text-underline-offset:2px}a:hover{color:var(--accent)}
.chart{text-align:right}.chart svg{width:150px;height:46px}.chart .lbl{font-size:11px;color:var(--mute)}
.delta{font-size:12px;color:var(--mute)}table{width:100%;border-collapse:collapse;font-size:14px;background:var(--card);
border:1px solid var(--line);border-radius:10px;overflow:hidden}th,td{padding:7px 10px;border-bottom:1px solid var(--line);
text-align:left}th{font-size:12px;color:var(--mute);font-weight:600}td.n{text-align:right;font-variant-numeric:tabular-nums}
.bad{color:#c92a2a}.ok{color:var(--rising)}footer{margin-top:40px;color:var(--mute);font-size:12px}
.brief{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:12px;
padding:14px 18px;margin:14px 0}.brief h3{margin:0 0 6px;font-size:17px}.brief p{margin:6px 0}
.brief ul{margin:8px 0 0;padding-left:18px}.brief li{margin:4px 0}.conf{font-size:11px;color:var(--mute)}
.badge{display:inline-block;font-size:11px;border:1px dashed var(--mute);color:var(--mute);border-radius:10px;
padding:0 7px;margin-left:6px}.outlook{font-size:12px;font-weight:600;margin-left:6px;color:var(--mute)}
.outlook.accelerating,.outlook.growing{color:var(--rising)}.outlook.cooling{color:var(--fading)}
@media (max-width:640px){.card{grid-template-columns:30px 1fr}.chart{grid-column:2;text-align:left}}
"""

JS = """
document.getElementById('q').addEventListener('input',e=>{const v=e.target.value.toLowerCase();
document.querySelectorAll('.card').forEach(c=>{c.style.display=c.textContent.toLowerCase().includes(v)?'':'none'})});
"""


def svg_chart(values: list[float], width: int = 150, height: int = 46) -> str:
    """Area sparkline; last point highlighted."""
    if not values or max(values) <= 0:
        return f'<svg viewBox="0 0 {width} {height}"><line x1="0" y1="{height - 2}" x2="{width}" y2="{height - 2}" ' \
               f'stroke="currentColor" stroke-opacity=".2"/></svg>'
    hi, n = max(values), len(values)
    step = width / max(n - 1, 1)
    pts = [(i * step, height - 3 - (v / hi) * (height - 8)) for i, v in enumerate(values)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = f"0,{height} {line} {width},{height}"
    lx, ly = pts[-1]
    return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="last {n} days">'
            f'<polygon points="{area}" fill="var(--accent)" fill-opacity=".12"/>'
            f'<polyline points="{line}" fill="none" stroke="var(--accent)" stroke-width="1.8" stroke-linejoin="round"/>'
            f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="2.8" fill="var(--accent)"/></svg>')


def _host(url: str) -> str:
    h = urlsplit(url).netloc.lower()
    return h.removeprefix("www.")


def render_html(d: ReportData, alert_z: float = 4.0) -> str:
    e = escape
    local = d.as_of.astimezone(ZoneInfo(d.tz))
    out: list[str] = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>Trend report {d.day:%Y-%m-%d}</title><style>{CSS}</style></head><body><main>",
        f"<h1>Trend report — {d.day:%A, %B %d, %Y}</h1>",
        f"<div class='meta'>Generated {local:%Y-%m-%d %H:%M} ({e(d.tz)}) · {d.stats.get('signals_24h', 0):,} signals "
        f"from {d.stats.get('sources_24h', 0)} sources in the last 24 h · {d.history_days:.0f} days of history</div>",
    ]
    if d.warming_up and d.history_days < 7:
        out.append(f"<div class='warn'><b>Warming up:</b> {d.warming_up} of {d.scanned} active terms don't have 7 days "
                   "of history yet, so few trends can be judged.</div>")

    b = d.briefing
    if b is not None and getattr(b, "notes", None):
        li = "".join(f"<li><b>{e(n.label)}</b> <span class='conf'>({e(n.confidence)})</span> — {e(n.why_now)}"
                     + (f"<br><span class='why'>Angle: {e(n.angle)} · Next: {e(n.watch_next)}</span>" if n.angle else "")
                     + "</li>" for n in b.notes[:6])
        out.append("<h2>Briefing</h2><div class='brief'>"
                   + (f"<h3>{e(b.headline)}</h3>" if b.headline else "")
                   + (f"<p>{e(b.summary)}</p>" if b.summary else "")
                   + (f"<p><b>Watch:</b> {e(' · '.join(b.watch))}</p>" if b.watch else "")
                   + f"<ul>{li}</ul></div>")

    out.append(f"<h2>Top trends ({len(d.trends)})</h2>")
    if d.trends:
        out.append("<input id='q' placeholder='Filter trends, sources, categories…' aria-label='filter'>")
    for i, t in enumerate(d.trends, 1):
        icon, cls = STAGE.get(t.lifecycle_stage, ("", ""))
        delta = d.deltas.get(t.trend_id)
        dtxt = "new today" if delta is None else f"{delta:+.0f} vs yesterday"
        chips = "".join(f"<span class='chip'>{e(c)}</span>" for c in t.categories)
        chips += "".join(f"<span class='chip'>{e(r)}</span>" for r in t.regions if r != "global")
        if d.moods.get(t.trend_id):
            chips += f"<span class='chip'>mood: {e(d.moods[t.trend_id])}</span>"
        related = d.related.get(t.trend_id) or []
        ev = d.evidence.get(t.trend_id) or []
        items = "".join(
            f"<li><a href='{e(x.url)}' target='_blank' rel='noopener'>{e(x.title[:140] or _host(x.url))}</a> "
            f"<span class='src'>{e(x.source.removeprefix('rss_'))}</span></li>" for x in ev if x.url) or \
            "".join(f"<li><a href='{e(u)}' target='_blank' rel='noopener'>{e(_host(u))}</a></li>" for u in t.evidence_urls[:3])
        out.append(
            f"<div class='card'><div class='rank'>{i}</div><div>"
            f"<div><span class='score'>{t.score:.0f}</span><span class='title'>{e(t.label)}</span>"
            f"<span class='stage {cls}'>{icon} {e(t.lifecycle_stage)}</span>"
            + (f"<span class='outlook {e((t.forecast or {}).get('outlook', ''))}'>{e(outlook_text(t))}</span>"
               if t.forecast else "")
            + ("<span class='badge' title='Judged against comparable sources while this source builds its own "
               "history'>day-one</span>" if t.provisional else "")
            + ("<span class='badge' title='Strong spike in one category; not yet confirmed across "
               "categories'>runner-up</span>" if (t.signals or {}).get("runner_up") else "") + "</div>"
            + (f"<div class='summary'>{e(t.summary)}</div>" if t.summary else "")
            + f"<div class='why'>{e(d.why.get(t.trend_id) or f'z {t.max_z:.1f}')}</div>"
            + (f"<div class='why'>Also: {e(', '.join(related[:8]))}</div>" if related else "")
            + f"<div class='chips'>{chips}</div>"
            + (f"<ul class='ev'>{items}</ul>" if items else "")
            + f"</div><div class='chart'>{svg_chart(d.series.get(t.trend_id, []))}"
              f"<div class='lbl'>14 days</div><div class='delta'>{e(dtxt)}</div></div></div>")
    if not d.trends:
        out.append("<p class='meta'>No trends passed the spike and cross-category tests today.</p>")

    out.append("<h2>New today</h2>")
    if d.new_today:
        out.append("<ul>" + "".join(f"<li><b>{e(t.label)}</b> ({t.score:.0f}, {e(t.lifecycle_stage)}) — "
                                    f"{e(', '.join(t.categories))}</li>" for t in d.new_today) + "</ul>")
    else:
        out.append("<p class='meta'>Nothing new in the last 24 hours.</p>")

    if d.breakouts:
        out.append("<h2>Breaking now (last 6 h)</h2><table><tr><th>Term</th><th>Mentions</th><th>vs expected</th>"
                   "<th>Sources</th><th>Categories</th></tr>" + "".join(
                       f"<tr><td>{e(x.label)}</td><td class='n'>{x.recent:.0f}</td><td class='n'>{x.ratio:.1f}x</td>"
                       f"<td class='n'>{len(x.sources)}</td><td>{e(', '.join(x.categories))}</td></tr>"
                       for x in d.breakouts[:10]) + "</table>")

    out.append("<h2>Watchlist movers</h2>")
    if d.movers:
        out.append("<table><tr><th>Term</th><th>z</th><th>Today (UTC)</th><th>7 d vs prior</th><th>7 days</th></tr>")
        for m in d.movers[:20]:
            bell = " 🔔" if m.z is not None and m.z >= alert_z else ""
            z = "—" if m.z is None else f"{m.z:.1f}"
            wk = "—" if m.week_change is None else f"{m.week_change:+.0%}"
            out.append(f"<tr><td>{e(m.label)}{bell}</td><td class='n'>{z}</td><td class='n'>{m.today:.0f}</td>"
                       f"<td class='n'>{wk}</td><td><code>{e(m.spark)}</code></td></tr>")
        out.append("</table>")
    else:
        out.append("<p class='meta'>No watchlist terms mentioned yet.</p>")

    if d.health:
        bad = [h for h in d.health if h["last_status"] not in ("ok", "skipped")]
        out.append("<h2>Source health (24 h)</h2>")
        if not bad:
            out.append(f"<p class='ok'>All {len(d.health)} sources OK.</p>")
        else:
            out.append("<table><tr><th>Source</th><th>Status</th><th>Detail</th></tr>" + "".join(
                f"<tr><td>{e(h['source'])}</td><td class='bad'>{e(h['last_status'])}</td>"
                f"<td>{e((h.get('last_error') or '')[:160])}</td></tr>" for h in bad) + "</table>")

    out.append("<footer>Uncle Jay Knows · scores 0–100 combine spike strength, speed, how many kinds of sources show it, "
               "engagement and novelty (docs/SCORING.md). Links go to the original sources.</footer>")
    if getattr(d, "drafts", None):
        from trending_agent.content.report_hook import drafts_html
        out.append(drafts_html(d.drafts))
    out.append(f"</main><script>{JS}</script></body></html>")
    return "\n".join(out)


def write_html(db: Database, day: date | None = None, top: int = 25, settings: Settings | None = None,
               data: ReportData | None = None) -> Path:
    settings = settings or get_settings()
    data = data or gather(db, day, top, settings)
    path = Path(settings.paths.reports_dir) / f"{data.day:%Y-%m-%d}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(data, settings.thresholds.alert_watchlist_z), encoding="utf-8")
    return path
