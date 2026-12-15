"""
trending_agent/output/review.py

The daily review, kept in the database and mirrored into docs/REVIEW_LOG.md.

    save_review(db, day, trend_id, label, is_real="y")      # dashboard buttons call this (via the API)
    gate = decision_gate(db)                                # the four decision-gate numbers, live
    sync_review_log(db)                                     # rewrite the auto section of REVIEW_LOG.md

REVIEW_LOG.md keeps everything you wrote by hand. Only the block between
<!-- trend:auto:start --> and <!-- trend:auto:end --> is rewritten (it is added at the end
the first time).

Decision gate (docs/REVIEW_LOG.md):
    precision     share of reviewed top trends marked real, last 14 days        pass >= 70%
    lead days     for real trends you had NOT seen elsewhere first: days from the
                  agent's first flag (trend_history) until news sources carried the term
                  (or until your review, if news never did)                    pass >= 3
    still growing real trends reviewed 14+ days ago that are still listed
                  (rising/peaking) or have more mentions now than then         pass >= 40%
    acted on      count of trends you acted on                                  pass: some
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

START, END = "<!-- trend:auto:start -->", "<!-- trend:auto:end -->"
YN = ("y", "n")


def _yn(v: Any) -> str | None:
    if v is None or v == "":
        return None
    s = str(v).strip().lower()[:1]
    if s not in YN:
        raise ValueError("answers must be y, n or empty")
    return s


def save_review(db: Database, day: date, trend_id: str, label: str, rank: int | None = None,
                score: float | None = None, is_real: Any = None, seen_elsewhere: Any = None,
                acted_on: Any = None, notes: str | None = None) -> dict:
    """Insert or update one review row. Fields left as None keep their stored value."""
    now = datetime.now(UTC)
    old = db.query("SELECT * FROM reviews WHERE day = ? AND trend_id = ?", [day, trend_id])
    row = old[0] if old else {"rank": rank, "score": score, "is_real": None, "seen_elsewhere": None,
                              "acted_on": None, "notes": ""}
    new = {
        "rank": rank if rank is not None else row["rank"],
        "score": score if score is not None else row["score"],
        "is_real": _yn(is_real) if is_real is not None else row["is_real"],
        "seen_elsewhere": _yn(seen_elsewhere) if seen_elsewhere is not None else row["seen_elsewhere"],
        "acted_on": _yn(acted_on) if acted_on is not None else row["acted_on"],
        "notes": (notes if notes is not None else row["notes"] or "")[:500],
    }
    db.execute("INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT (day, trend_id) DO UPDATE SET "
               "label = excluded.label, rank = excluded.rank, score = excluded.score, is_real = excluded.is_real, "
               "seen_elsewhere = excluded.seen_elsewhere, acted_on = excluded.acted_on, notes = excluded.notes, "
               "updated_at = excluded.updated_at",
               [day, trend_id, label, new["rank"], new["score"], new["is_real"], new["seen_elsewhere"],
                new["acted_on"], new["notes"], now])
    return {"day": day.isoformat(), "trend_id": trend_id, "label": label, **new}


def reviews(db: Database, day: date | None = None, since: date | None = None) -> list[dict]:
    sql, params = "SELECT * FROM reviews WHERE 1=1", []
    if day:
        sql += " AND day = ?"
        params.append(day)
    if since:
        sql += " AND day >= ?"
        params.append(since)
    return db.query(sql + " ORDER BY day, rank NULLS LAST, label", params)


@dataclass
class Gate:
    days_reviewed: int = 0
    reviewed: int = 0
    precision: float | None = None          # last 14 days
    leads: int = 0
    lead_days: float | None = None
    growing_checked: int = 0
    still_growing: float | None = None
    acted: int = 0
    passes: dict[str, bool | None] = field(default_factory=dict)
    weeks: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def decision_gate(db: Database, today: date | None = None) -> Gate:
    today = today or datetime.now(UTC).date()
    rows = reviews(db)
    g = Gate()
    if not rows:
        g.passes = {"precision": None, "lead_days": None, "still_growing": None, "acted": None}
        return g
    g.days_reviewed = len({r["day"] for r in rows})
    judged = [r for r in rows if r["is_real"] in YN]
    g.reviewed = len(judged)
    recent = [r for r in judged if r["day"] >= today - timedelta(days=14)]
    if recent:
        g.precision = round(sum(r["is_real"] == "y" for r in recent) / len(recent), 3)
    real = [r for r in judged if r["is_real"] == "y"]
    leads = [r for r in real if r["seen_elsewhere"] == "n"]
    g.leads = len(leads)
    if leads:
        ids = [r["trend_id"] for r in leads]
        first = {x["trend_id"]: x["f"] for x in db.query(             # first time the agent flagged it
            "SELECT trend_id, min(as_of) AS f FROM trend_history WHERE list_contains(?, trend_id) GROUP BY trend_id",
            [ids])}
        news = {x["term_id"]: x["f"] for x in db.query(
            "SELECT o.term_id, min(o.bucket_start) AS f FROM term_obs o JOIN (SELECT source FROM signals "
            "WHERE category = 'news' GROUP BY source) n USING (source) WHERE o.bucket_size = '1h' "
            "AND list_contains(?, o.term_id) GROUP BY o.term_id", [ids])}
        gaps = []
        for r in leads:
            f = first.get(r["trend_id"])
            if f is None:
                continue
            # lead = how long before news carried it (or before your review, if news never did)
            reached = news.get(r["trend_id"])
            end = max(reached, f) if reached is not None else \
                datetime.combine(r["day"], datetime.min.time(), tzinfo=UTC)
            gaps.append(max((end - f).total_seconds() / 86400, 0.0))
        g.lead_days = round(sum(gaps) / len(gaps), 1) if gaps else None
    old_real = [r for r in real if r["day"] <= today - timedelta(days=14)]
    if old_real:
        alive = 0
        for r in old_real:
            t = db.query("SELECT lifecycle_stage, last_seen FROM trends WHERE trend_id = ?", [r["trend_id"]])
            if t and t[0]["lifecycle_stage"] in ("rising", "peaking") and \
                    t[0]["last_seen"].date() >= today - timedelta(days=2):
                alive += 1
                continue
            then = db.scalar("SELECT coalesce(sum(count), 0) FROM term_obs WHERE term_id = ? AND bucket_size = '1d' "
                             "AND CAST(bucket_start AS DATE) = ?", [r["trend_id"], r["day"]]) or 0
            now_ = db.scalar("SELECT coalesce(sum(count), 0) FROM term_obs WHERE term_id = ? AND bucket_size = '1d' "
                             "AND bucket_start >= ?", [r["trend_id"], today - timedelta(days=1)]) or 0
            alive += int(now_ > then)
        g.growing_checked = len(old_real)
        g.still_growing = round(alive / len(old_real), 3)
    g.acted = sum(r["acted_on"] == "y" for r in rows)
    g.passes = {
        "precision": None if g.precision is None else g.precision >= 0.70,
        "lead_days": None if g.lead_days is None else g.lead_days >= 3,
        "still_growing": None if g.still_growing is None else g.still_growing >= 0.40,
        "acted": g.acted > 0 if g.reviewed else None,
    }
    weeks: dict[date, list[dict]] = {}
    for r in rows:
        weeks.setdefault(r["day"] - timedelta(days=r["day"].weekday()), []).append(r)
    for wk, rs in sorted(weeks.items()):
        j = [r for r in rs if r["is_real"] in YN]
        g.weeks.append({"week": wk.isoformat(), "days": len({r["day"] for r in rs}),
                        "real_pct": round(sum(r["is_real"] == "y" for r in j) / len(j), 3) if j else None,
                        "leads": sum(r["is_real"] == "y" and r["seen_elsewhere"] == "n" for r in rs),
                        "acted": sum(r["acted_on"] == "y" for r in rs)})
    return g


def _cell(v: Any) -> str:
    return str(v or "").replace("|", "\\|").replace("\n", " ")


def render_auto_block(db: Database, today: date | None = None) -> str:
    g = decision_gate(db, today)
    pct = lambda v: "—" if v is None else f"{v:.0%}"
    mark = lambda ok: "" if ok is None else (" ✅" if ok else " ❌")
    L = [START, "", "## Auto: decision gate (from the dashboard reviews)", "",
         "| Question | Pass mark | Result |", "|---|---|---|",
         f"| Share of top trends that are real (last 2 weeks) | ≥ 70% | {pct(g.precision)}{mark(g.passes.get('precision'))} |",
         f"| Average lead time on real trends you hadn't seen | ≥ 3 days | "
         f"{'—' if g.lead_days is None else f'{g.lead_days:.1f} days'}{mark(g.passes.get('lead_days'))} |",
         f"| Real trends still growing 2+ weeks later | ≥ 40% | {pct(g.still_growing)}"
         f"{f' of {g.growing_checked}' if g.growing_checked else ''}{mark(g.passes.get('still_growing'))} |",
         f"| Trends you acted on | some | {g.acted}{mark(g.passes.get('acted'))} |", "",
         f"_{g.days_reviewed} days reviewed, {g.reviewed} trends judged, {g.leads} leads._", ""]
    if g.weeks:
        L += ["### Weekly summary (auto)", "", "| Week of | Days reviewed | Real (avg %) | Leads | Acted on |",
              "|---|--:|--:|--:|--:|"]
        L += [f"| {w['week']} | {w['days']} | {pct(w['real_pct'])} | {w['leads']} | {w['acted']} |" for w in g.weeks]
        L.append("")
    by_day: dict[date, list[dict]] = {}
    for r in reviews(db):
        by_day.setdefault(r["day"], []).append(r)
    if by_day:
        L += ["### Daily log (auto)", ""]
    for day in sorted(by_day, reverse=True):
        rs = by_day[day]
        L += [f"#### {day.isoformat()}", "", "| # | Trend | Real? (y/n) | Seen elsewhere first? | Acted on? | Notes |",
              "|--:|---|---|---|---|---|"]
        L += [f"| {r['rank'] or ''} | {_cell(r['label'])} | {r['is_real'] or ''} | {r['seen_elsewhere'] or ''} | "
              f"{r['acted_on'] or ''} | {_cell(r['notes'])} |" for r in rs]
        real = sum(r["is_real"] == "y" for r in rs)
        L += ["", f"Real: {real} / {len(rs)} · Leads: "
                  f"{sum(r['is_real'] == 'y' and r['seen_elsewhere'] == 'n' for r in rs)} · "
                  f"Acted: {sum(r['acted_on'] == 'y' for r in rs)}", ""]
    L.append(END)
    return "\n".join(L)


def review_log_path() -> Path:
    from trending_agent.core.config import ROOT
    return ROOT / "docs" / "REVIEW_LOG.md"


def sync_review_log(db: Database, path: Path | None = None, today: date | None = None) -> Path:
    path = path or review_log_path()
    text = path.read_text(encoding="utf-8") if path.exists() else "# Review Log\n"
    block = render_auto_block(db, today)
    if START in text and END in text:
        a, b = text.index(START), text.index(END) + len(END)
        text = text[:a] + block + text[b:]
    else:
        text = text.rstrip() + "\n\n---\n\n" + block + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
