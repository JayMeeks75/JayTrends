"""
trending_agent/output/api.py

Local read-only API (FastAPI). Start with `trend serve` (or `trend run --serve` to run it
next to the scheduler: one process, so the database isn't locked). Interactive docs at
http://127.0.0.1:8000/docs.

    pip install -e ".[api]"

GET /health                         status, data freshness, counts
GET /trends                         ?stage=rising&category=developer&region=US&min_score=50&limit=25
GET /trends/{trend_id}              one trend: summary, why, evidence, 30-day series, score history, related terms
GET /terms/{term}                   daily counts per source for any term (60 days); ?days=
GET /search?q=nvidia                terms matching a word, with their last-7-day mentions
GET /watchlist                      watchlist movers
GET /sources                        source health
GET /metrics                        collection volume, errors, storage
GET /reports                        list of report files
GET /reports/latest                 latest HTML report (or ?format=md)
GET /reports/{YYYY-MM-DD}           a day's report

v0.2 dashboard (open http://127.0.0.1:8000/ or run `trend dashboard`):
GET  /dashboard                     the interactive dashboard (one page, works offline)
GET  /api/overview                  everything the dashboard's first screen needs
GET  /api/trend/{trend_id}          detail: daily + hourly series, forecast, spread, evidence, analyst note
GET  /api/briefing                  latest analyst briefing (?day=YYYY-MM-DD)
GET  /api/reviews  POST /api/review today's review answers / save one (mirrors docs/REVIEW_LOG.md)
GET  /api/gate                      decision-gate numbers, live
POST /api/refresh                   re-run detection now

Binds to 127.0.0.1 by default (only this computer). Set API_HOST=0.0.0.0 to reach it
from your phone on the same Wi-Fi; there is no login, so don't expose it to the internet.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from trending_agent.core.config import get_settings
from trending_agent.core.logging_setup import get_logger

log = get_logger(__name__)


def _loads(v: Any) -> Any:
    if isinstance(v, str) and v[:1] in "[{":
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _row(r: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, (datetime, date)) else _loads(v)) for k, v in r.items()}


class ContentStatusIn(BaseModel):
    """POST /api/content/{id}/status body."""
    status: str
    force: bool = False


class ContentTextIn(BaseModel):
    """PUT /api/content/{id} body: new title and/or text (keep [n] markers; posts split by a --- line)."""
    title: str | None = None
    body: str | None = None


class ContentMakeIn(BaseModel):
    """POST /api/content/make body."""
    trend_id: str | None = None
    formats: list[str] | None = None
    force: bool = False
    llm: bool = True


class CliIn(BaseModel):
    args: list[str]


class ReviewIn(BaseModel):
    """POST /api/review body. y / n / "" (clear) for the three answers; omitted fields stay as stored."""
    trend_id: str
    label: str
    day: str | None = None
    rank: int | None = None
    score: float | None = None
    is_real: str | None = None
    seen_elsewhere: str | None = None
    acted_on: str | None = None
    notes: str | None = None


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
_WRITES = {"POST", "PUT", "PATCH", "DELETE"}


def _host_only(value: str) -> str:
    """'127.0.0.1:8000' -> '127.0.0.1'; 'http://localhost:8000/x' -> 'localhost'; '[::1]:80' -> '[::1]'."""
    from urllib.parse import urlsplit
    v = (value or "").strip().lower()
    if "://" in v:
        return (urlsplit(v).hostname or "").lower()
    if v.startswith("["):
        return v.split("]")[0] + "]"
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def _guard_requests(app) -> None:
    """Block other websites from driving this local API through your browser.

    - Host check (DNS rebinding): when the API listens on this PC only, requests must name
      127.0.0.1 / localhost. Skipped when API_HOST is 0.0.0.0 (Docker, LAN).
    - Origin check (CSRF): a POST/PUT/PATCH/DELETE sent by a web page must come from this
      dashboard's own address. Requests with no Origin/Referer (curl, scripts) are allowed.
    """
    from fastapi.responses import JSONResponse

    bind = (os.getenv("API_HOST") or "127.0.0.1").strip().lower()
    host_check = bind not in ("0.0.0.0", "::", "")
    allowed = _LOCAL_HOSTS | ({bind} if host_check else set())

    @app.middleware("http")
    async def _guard(request, call_next):
        host = _host_only(request.headers.get("host", ""))
        if host_check and host and host not in allowed:
            return JSONResponse({"detail": "host not allowed"}, status_code=403)
        if request.method in _WRITES:
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and origin.lower() != "null" and _host_only(origin) != host:
                return JSONResponse({"detail": "cross-site request blocked"}, status_code=403)
            if origin.lower() == "null":
                return JSONResponse({"detail": "cross-site request blocked"}, status_code=403)
        return await call_next(request)


_CLI_BLOCKED = {"run", "serve", "dashboard"}      # would start a second scheduler or web server
_CLI_LOCK = threading.Lock()                      # one forwarded command at a time


def cli_token_path(settings=None) -> Path:
    """Where the running server keeps the secret that lets `trend` commands use it.
    Only programs that can read your data folder can read it; web pages can't."""
    s = settings or get_settings()
    return Path(s.paths.data_dir) / ".cli_token"


def _write_cli_token(settings) -> str:
    import secrets
    token = secrets.token_hex(24)
    path = cli_token_path(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
    except OSError:
        log.warning("could not write %s: commands can't use the running server", path)
    return token


def create_app(db=None):
    try:
        from fastapi import FastAPI, Header, HTTPException, Query
        from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
    except ImportError as e:
        raise RuntimeError('FastAPI is not installed: pip install -e ".[api]"') from e

    from trending_agent import __version__
    from trending_agent.core.models import Trend

    settings = get_settings()
    app = FastAPI(title="Uncle Jay Knows", version=__version__,
                  description="Read-only API over your local trend database.")

    _guard_requests(app)
    cli_token = _write_cli_token(settings)

    @app.post("/api/cli", include_in_schema=False)
    def cli_proxy(body: CliIn, x_trend_token: str = Header("")) -> dict:
        """Run a `trend ...` command inside this process, which already holds the database.
        Used by the `trend` command when the database is busy (trend run --serve)."""
        import hmac
        if not hmac.compare_digest(x_trend_token, cli_token):
            raise HTTPException(403, "bad or missing token")
        if not body.args or body.args[0] in _CLI_BLOCKED:
            raise HTTPException(400, f"can't forward: {' '.join(body.args[:1]) or '(nothing)'}")
        from typer.testing import CliRunner

        from trending_agent.cli import app as cli_app
        with _CLI_LOCK:
            res = CliRunner().invoke(cli_app, body.args, env={"COLUMNS": "140", "TREND_FORWARDED": "1"})
        out = res.output
        if res.exception and not isinstance(res.exception, SystemExit):
            out += f"\nError: {res.exception}"
        return {"exit_code": res.exit_code, "output": out}

    def get() -> Any:
        if db is not None:
            return db
        from trending_agent.storage.db import get_db
        return get_db()

    def trend_obj(r: dict) -> Trend:
        r = {k: v for k, v in r.items() if v is not None or k not in ("detector", "provisional", "forecast", "signals")}
        return Trend(**{**r, **{k: _loads(r.get(k)) or [] for k in ("terms", "sources", "categories", "regions",
                                                                     "evidence_urls")}})

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/dashboard")

    # ------------------------------------------------------------ dashboard (v0.2)
    from fastapi.responses import HTMLResponse

    def local_today() -> date:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(settings.timezone)).date()

    @app.get("/dashboard", include_in_schema=False)
    def dashboard():
        page = Path(__file__).with_name("dashboard.html")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    @app.get("/api/overview")
    def overview(limit: int = Query(60, ge=1, le=300), hours: int = Query(36, ge=1, le=720)) -> dict:
        from trending_agent.detection.emergence import history_span_days
        from trending_agent.detection.forecast import _series, find_breakouts
        from trending_agent.intelligence.briefing import load_briefing
        from trending_agent.monitoring.source_health import source_health
        from trending_agent.output.review import decision_gate, reviews
        from trending_agent.scoring.score import load_scoring
        d = get()
        now = datetime.now(UTC)
        rows = d.query("SELECT t.*, m.detector, m.provisional, m.forecast, m.signals FROM trends t "
                       "LEFT JOIN trend_meta m USING (trend_id) WHERE t.last_seen >= ? ORDER BY t.score DESC LIMIT ?",
                       [now - timedelta(hours=hours), limit])
        trends_out = []
        for r in rows:
            x = _row(r)
            terms = x.get("terms") or [x["trend_id"]]
            x["spark"] = _series(d, terms, "1d", 15, now)
            x["detector"] = x.get("detector") or "spike"
            x["provisional"] = bool(x.get("provisional"))
            x["forecast"] = x.get("forecast") or {}
            x["signals"] = x.get("signals") or {}
            trends_out.append(x)
        taken = {t for x in trends_out for t in (x.get("terms") or [x["trend_id"]])}
        try:
            br = [b.__dict__ for b in find_breakouts(d, now, load_scoring().detection.breakout, exclude=taken)]
        except Exception:
            log.debug("breakouts failed", exc_info=True)
            br = []
        health = [h for h in source_health(d, days=1) if h.enabled and h.state not in ("skipped", "never_run")]
        problems = [{"source": h.source, "state": h.state, "problem": h.problem or h.last_error or ""}
                    for h in health if h.state in ("failing", "stale", "paused")]
        today = local_today()
        last = d.scalar("SELECT max(fetched_at) FROM signals")
        return {
            "now": now.isoformat(), "today": today.isoformat(), "version": __version__,
            "last_signal": last.isoformat() if last else None,
            "signals_24h": d.scalar("SELECT count(*) FROM signals WHERE fetched_at > ?", [now - timedelta(hours=24)]),
            "sources_24h": d.scalar("SELECT count(DISTINCT source) FROM signals WHERE fetched_at > ?",
                                    [now - timedelta(hours=24)]),
            "history_days": round(history_span_days(d, now), 1),
            "trends": trends_out, "breakouts": br, "briefing": load_briefing(d),
            "health": {"ok": len(health) - len(problems), "problems": problems},
            "reviews": [_row(r) for r in reviews(d, day=today)], "gate": decision_gate(d, today).to_dict(),
        }

    @app.get("/api/trend/{trend_id}")
    def trend_detail(trend_id: str) -> dict:
        from trending_agent.clustering.cluster import related_labels
        from trending_agent.detection.forecast import _series, spread_path
        from trending_agent.intelligence.briefing import load_briefing
        from trending_agent.intelligence.explain import evidence, why
        d = get()
        rows = d.query("SELECT t.*, m.detector, m.provisional, m.forecast, m.signals FROM trends t "
                       "LEFT JOIN trend_meta m USING (trend_id) WHERE t.trend_id = ?", [trend_id])
        if not rows:
            raise HTTPException(404, f"no trend '{trend_id}'")
        r = rows[0]
        t = trend_obj({k: v for k, v in r.items() if k not in ("updated_at",)}
                      | {"detector": r.get("detector") or "spike", "provisional": bool(r.get("provisional")),
                         "forecast": _loads(r.get("forecast")) or {}, "signals": _loads(r.get("signals")) or {}})
        now = datetime.now(UTC)
        terms = t.terms or [trend_id]
        b = load_briefing(d)
        note = next((n for n in b.get("notes", []) if n.get("trend_id") == trend_id), None)
        hist = d.query("SELECT as_of, score, lifecycle_stage FROM trend_history WHERE trend_id = ? ORDER BY as_of",
                       [trend_id])
        by_src = d.query("SELECT source, sum(count) AS c FROM term_obs WHERE bucket_size = '1h' AND bucket_start >= ? "
                         "AND list_contains(?, term_id) GROUP BY source ORDER BY c DESC LIMIT 15",
                         [now - timedelta(hours=48), terms])
        return {**_row(r), "detector": t.detector, "provisional": t.provisional, "forecast": t.forecast,
                "signals": t.signals, "why": why(d, t), "related": related_labels(d, t),
                "daily_30d": _series(d, terms, "1d", 31, now), "hourly_48h": _series(d, terms, "1h", 48, now),
                "spread": spread_path(d, terms, now), "by_source_48h": [_row(x) for x in by_src],
                "history": [_row(h) for h in hist[-300:]], "note": note,
                "evidence": [{"title": e.title, "url": e.url, "source": e.source, "category": e.category,
                              "published_at": e.published_at.isoformat() if e.published_at else None}
                             for e in evidence(d, t, limit=12)]}

    @app.get("/api/briefing")
    def briefing(day: str | None = None) -> dict:
        from trending_agent.intelligence.briefing import load_briefing
        return load_briefing(get(), date.fromisoformat(day) if day else None)

    @app.get("/api/reviews")
    def list_reviews(day: str | None = None) -> list[dict]:
        from trending_agent.output.review import reviews
        return [_row(r) for r in reviews(get(), day=date.fromisoformat(day) if day else local_today())]

    @app.post("/api/review")
    def post_review(body: ReviewIn) -> dict:
        from trending_agent.output.review import save_review, sync_review_log
        d = get()
        day = date.fromisoformat(body.day) if body.day else local_today()
        try:
            row = save_review(d, day, body.trend_id, body.label, body.rank, body.score, body.is_real,
                              body.seen_elsewhere, body.acted_on, body.notes)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        try:
            sync_review_log(d)
        except OSError:
            pass                                    # log file locked/read-only: the database still has it
        return row

    @app.get("/api/gate")
    def gate() -> dict:
        from trending_agent.output.review import decision_gate
        return decision_gate(get(), local_today()).to_dict()

    @app.post("/api/refresh")
    def refresh() -> dict:
        from trending_agent.detection.engine import detect
        from trending_agent.scoring.rank import save_trends
        d = get()
        res = detect(d)
        if res.trends:
            save_trends(d, res.trends)
            try:
                from trending_agent.intelligence.summarize import summarize_trends
                summarize_trends(d, res.trends, llm=False)
            except Exception:
                log.debug("summaries after detect failed", exc_info=True)
        return {"trends": len(res.trends), "day_one": res.coldstart, "scanned": res.scanned}

    # ---------------------------------------------------------------- content
    @app.get("/content", include_in_schema=False)
    def content_page():
        page = Path(__file__).with_name("content.html")
        return HTMLResponse(page.read_text(encoding="utf-8"))

    @app.get("/api/content")
    def content_list(day: str | None = None, status: str | None = None,
                     limit: int = Query(100, ge=1, le=1000)) -> list[dict]:
        from trending_agent.content.store import list_items
        when = None
        if day:
            try:
                when = date.fromisoformat(day)
            except ValueError:
                raise HTTPException(400, "use YYYY-MM-DD") from None
        return [i.to_dict() for i in list_items(get(), day=when, status=status, limit=limit)]

    @app.get("/api/content/{item_id}")
    def content_get(item_id: str) -> dict:
        from trending_agent.content.publish import publish_item
        from trending_agent.content.store import ContentError, get_item, sync_from_file
        d = get()
        it = get_item(d, item_id)
        if it is None:
            raise HTTPException(404, f"no content item '{item_id}'")
        it = sync_from_file(d, it)
        try:
            previews = {r.channel: r.texts for r in publish_item(d, item_id, dry_run=True)}
        except ContentError:
            previews = {}
        return {**it.to_dict(), "previews": previews}

    @app.put("/api/content/{item_id}")
    def content_edit(item_id: str, body: ContentTextIn) -> dict:
        from trending_agent.content.store import ContentError, update_text
        try:
            return update_text(get(), item_id, body.title, body.body).to_dict()
        except ContentError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/content/{item_id}/status")
    def content_status(item_id: str, body: ContentStatusIn) -> dict:
        from trending_agent.content.store import ContentError, set_status
        if body.status not in ("draft", "approved", "rejected"):
            raise HTTPException(400, "status must be draft, approved or rejected (publish with the CLI)")
        try:
            return set_status(get(), item_id, body.status, force=body.force).to_dict()
        except ContentError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/content/make")
    def content_make(body: ContentMakeIn) -> dict:
        from trending_agent.content.pipeline import run_content
        run = run_content(get(), trend_id=body.trend_id, formats=body.formats, force=body.force, llm=body.llm)
        return {"day": run.day.isoformat(), "made": [i.id for i in run.made], "kept": [i.id for i in run.kept],
                "skipped": [{"trend": a, "reason": b} for a, b in run.skipped], "llm": run.llm}

    @app.get("/health")
    def health() -> dict:
        d = get()
        last = d.scalar("SELECT max(fetched_at) FROM signals")
        return {"status": "ok", "version": __version__, "last_signal": last.isoformat() if last else None,
                "counts": d.stats()}

    @app.get("/trends")
    def trends(stage: str | None = None, category: str | None = None, region: str | None = None,
               min_score: float = 0.0, limit: int = Query(25, ge=1, le=500), days: int = Query(2, ge=1, le=3650)) -> list[dict]:
        d = get()
        sql = "SELECT * FROM trends WHERE score >= ? AND last_seen >= ?"
        params: list[Any] = [min_score, datetime.now(UTC) - timedelta(days=days)]
        if stage:
            sql += " AND lifecycle_stage = ?"
            params.append(stage)
        if category:
            sql += " AND list_contains(CAST(categories AS VARCHAR[]), ?)"
            params.append(category)
        if region:
            sql += " AND list_contains(CAST(regions AS VARCHAR[]), ?)"
            params.append(region.upper())
        sql += " ORDER BY score DESC LIMIT ?"
        params.append(limit)
        return [_row(r) for r in d.query(sql, params)]

    @app.get("/trends/{trend_id}")
    def trend(trend_id: str) -> dict:
        from trending_agent.clustering.cluster import related_labels
        from trending_agent.detection.timeseries import load_series
        from trending_agent.intelligence.explain import evidence, why
        d = get()
        rows = d.query("SELECT * FROM trends WHERE trend_id = ?", [trend_id])
        if not rows:
            raise HTTPException(404, f"no trend '{trend_id}'")
        t = trend_obj(rows[0])
        hist = d.query("SELECT as_of, score, lifecycle_stage FROM trend_history WHERE trend_id = ? ORDER BY as_of",
                       [trend_id])
        return {**_row(rows[0]), "why": why(d, t), "related": related_labels(d, t),
                "series_30d": load_series(d, trend_id, "1d", buckets=30),
                "history": [_row(h) for h in hist[-200:]],
                "evidence": [{"title": e.title, "url": e.url, "source": e.source, "category": e.category,
                              "published_at": e.published_at.isoformat() if e.published_at else None,
                              "metrics": e.metrics} for e in evidence(d, t, limit=10)]}

    @app.get("/terms/{term}")
    def term(term: str, days: int = Query(60, ge=1, le=365)) -> dict:
        from trending_agent.extraction.canonicalize import Canonicalizer
        d = get()
        hit = Canonicalizer().canonical(term)
        tid = hit[0] if hit else term.lower()
        since = datetime.now(UTC) - timedelta(days=days)
        rows = d.query("SELECT CAST(bucket_start AS DATE) AS day, source, sum(count) AS count FROM term_obs "
                       "WHERE term_id = ? AND bucket_size = '1d' AND bucket_start >= ? GROUP BY ALL ORDER BY day",
                       [tid, since])
        label = d.scalar("SELECT label FROM terms WHERE term_id = ?", [tid])
        if label is None and not rows:
            raise HTTPException(404, f"term '{term}' has never been seen")
        by_day: dict[str, int] = {}
        for r in rows:
            by_day[r["day"].isoformat()] = by_day.get(r["day"].isoformat(), 0) + int(r["count"])
        return {"term_id": tid, "label": label or term, "daily_total": by_day, "by_source": [_row(r) for r in rows]}

    @app.get("/search")
    def search(q: str = Query(..., min_length=2), limit: int = Query(25, ge=1, le=200)) -> list[dict]:
        d = get()
        since = datetime.now(UTC) - timedelta(days=7)
        rows = d.query(
            "SELECT t.term_id, t.label, t.kind, coalesce(sum(o.count), 0) AS mentions_7d FROM terms t "
            "LEFT JOIN term_obs o ON o.term_id = t.term_id AND o.bucket_size = '1d' AND o.bucket_start >= ? "
            "WHERE t.term_id ILIKE ? OR t.label ILIKE ? GROUP BY ALL ORDER BY mentions_7d DESC LIMIT ?",
            [since, f"%{q.lower()}%", f"%{q}%", limit])
        return [_row(r) for r in rows]

    @app.get("/watchlist")
    def watchlist() -> list[dict]:
        from trending_agent.output.report_md import watchlist_movers
        return [m.__dict__ for m in watchlist_movers(get(), datetime.now(UTC), settings.thresholds.baseline_buckets)]

    @app.get("/sources")
    def sources(days: int = Query(7, ge=1, le=90)) -> list[dict]:
        from trending_agent.monitoring.source_health import source_health
        out = []
        for h in source_health(get(), days=days):
            row = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in h.__dict__.items()}
            row["quota_pct"] = h.quota_pct
            out.append(row)
        return out

    @app.get("/metrics")
    def metrics(days: int = Query(7, ge=1, le=90)) -> dict:
        from trending_agent.monitoring.metrics import collect_metrics
        m = collect_metrics(get(), days=days)
        return {"days": m.days, "totals": m.totals, "storage": m.storage, "daily": [_row(r) for r in m.daily],
                "by_category": m.by_category, "top_sources": m.top_sources}

    reports_dir = Path(settings.paths.reports_dir)

    @app.get("/reports")
    def reports() -> list[dict]:
        files = sorted(reports_dir.glob("*.md"), reverse=True)
        return [{"date": f.stem, "md": f"/reports/{f.stem}?format=md",
                 "html": f"/reports/{f.stem}" if (reports_dir / f"{f.stem}.html").exists() else None} for f in files]

    def _report(day: str, fmt: str):
        f = reports_dir / f"{day}.{'md' if fmt == 'md' else 'html'}"
        if not f.exists():
            raise HTTPException(404, f"no {fmt} report for {day}")
        if fmt == "md":
            return PlainTextResponse(f.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")
        return FileResponse(f, media_type="text/html")

    @app.get("/reports/latest")
    def latest(format: str = Query("html", pattern="^(html|md)$")):
        files = sorted(reports_dir.glob(f"*.{format}"))
        if not files:
            raise HTTPException(404, "no reports yet: run `trend report`")
        return _report(files[-1].stem, format)

    @app.get("/reports/{day}")
    def report_day(day: str, format: str = Query("html", pattern="^(html|md)$")):
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "use YYYY-MM-DD") from None
        return _report(day, format)

    return app


def serve(host: str = "127.0.0.1", port: int = 8000, db=None, log_level: str = "warning") -> None:
    try:
        import uvicorn
    except ImportError as e:
        raise RuntimeError('uvicorn is not installed: pip install -e ".[api]"') from e
    uvicorn.run(create_app(db), host=host, port=port, log_level=log_level)


def serve_in_thread(host: str = "127.0.0.1", port: int = 8000, db=None):
    """Run the API in a background thread (used by `trend run --serve`)."""
    import threading

    import uvicorn
    server = uvicorn.Server(uvicorn.Config(create_app(db), host=host, port=port, log_level="warning"))
    th = threading.Thread(target=server.run, name="api", daemon=True)
    th.start()
    return server
