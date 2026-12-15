"""
trending_agent/output/alerts.py

Push alerts to Discord, Slack, email or your phone (ntfy) when something needs a look:

  trend       a trend scores >= thresholds.alert_score (default 80)
  watchlist   a watchlist term spikes, z >= thresholds.alert_watchlist_z (default 4)
  source      a source starts failing or goes stale

Channels are switched on by filling in .env (any combination):

    DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...     # Server settings > Integrations > Webhooks
    SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...       # api.slack.com/messaging/webhooks
    NTFY_TOPIC=my-secret-trend-topic                             # free phone push: ntfy.sh app, subscribe to the topic
    NTFY_SERVER=https://ntfy.sh                                  # optional, for a self-hosted server
    SMTP_HOST=smtp.gmail.com  SMTP_PORT=587  SMTP_USER=...  SMTP_PASSWORD=...   # Gmail: use an app password
    ALERT_EMAIL_TO=you@example.com  ALERT_EMAIL_FROM=...           # FROM defaults to SMTP_USER

Each alert is sent once per `alerts.cooldown_hours` (24); a trend alerts again sooner only
if its score rises by 10+ points.

    from trending_agent.output.alerts import find_alerts, send_alerts
    alerts = find_alerts(db, trends)
    results = send_alerts(alerts)                 # {"discord": "ok", "email": "error: ..."}
"""
from __future__ import annotations

import smtplib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import TYPE_CHECKING

import httpx

from trending_agent.core.config import Settings, get_settings, secret
from trending_agent.core.logging_setup import get_logger
from trending_agent.core.models import Trend

if TYPE_CHECKING:
    from trending_agent.storage.db import Database

log = get_logger(__name__)
DEFAULTS = {"enabled": True, "trends": True, "watchlist": True, "source_problems": True, "cooldown_hours": 24,
            "max_per_run": 10}
STAGE_ICON = {"rising": "▲", "emerging": "✦", "peaking": "●", "fading": "▼"}


@dataclass
class Alert:
    kind: str                     # trend | watchlist | source | test
    key: str                      # cooldown key
    title: str
    body: str
    score: float = 0.0
    links: list[str] = field(default_factory=list)
    color: int = 0x2B90D9

    @property
    def text(self) -> str:
        return "\n".join([self.title, self.body, *self.links[:3]])


def alert_settings(settings: Settings | None = None) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update(getattr(settings or get_settings(), "alerts", None) or {})
    return cfg


def channels() -> list[str]:
    out = []
    if secret("DISCORD_WEBHOOK_URL"):
        out.append("discord")
    if secret("SLACK_WEBHOOK_URL"):
        out.append("slack")
    if secret("NTFY_TOPIC"):
        out.append("ntfy")
    if secret("SMTP_HOST") and secret("ALERT_EMAIL_TO"):
        out.append("email")
    return out


# ------------------------------------------------------------------ finding --

def _trend_alert(t: Trend) -> Alert:
    body = f"{STAGE_ICON.get(t.lifecycle_stage, '')} {t.lifecycle_stage} · score {t.score:.0f} · z {t.max_z:.1f} · " \
           f"{', '.join(t.categories)}"
    if t.summary:
        body += f"\n{t.summary}"
    return Alert("trend", f"trend:{t.trend_id}", f"🔥 Trending: {t.label}", body, t.score, t.evidence_urls[:3], 0xE8590C)


def find_alerts(db: Database, trends: list[Trend], settings: Settings | None = None,
                now: datetime | None = None, include_watchlist: bool = True,
                include_sources: bool = True) -> list[Alert]:
    """What deserves an alert right now (cooldowns applied)."""
    from trending_agent.storage.db import get_state
    settings = settings or get_settings()
    cfg = alert_settings(settings)
    if not cfg.get("enabled", True):
        return []
    now = now or datetime.now(UTC)
    th = settings.thresholds
    found: list[Alert] = []
    if cfg.get("trends", True):
        found += [_trend_alert(t) for t in trends if t.score >= th.alert_score and t.lifecycle_stage != "fading"]
    if include_watchlist and cfg.get("watchlist", True):
        from trending_agent.output.report_md import watchlist_movers
        for m in watchlist_movers(db, now, th.baseline_buckets):
            if m.z is not None and m.z >= th.alert_watchlist_z:
                found.append(Alert("watchlist", f"watch:{m.label.lower()}", f"👀 Watchlist spike: {m.label}",
                                   f"z {m.z:.1f} · {m.today:.0f} mentions today · 7 days {m.spark}", m.z, [], 0x7048E8))
    if include_sources and cfg.get("source_problems", True):
        from trending_agent.monitoring.source_health import problems
        for h in problems(db, now=now):
            found.append(Alert("source", f"source:{h.source}:{h.state}", f"⚠️ Source {h.state}: {h.source}",
                               h.problem, 0, [], 0xC92A2A))

    state = get_state()
    cooldown = timedelta(hours=float(cfg.get("cooldown_hours", 24)))
    out = []
    for a in found:
        last = state.get(f"alert:{a.key}") or {}
        at = datetime.fromisoformat(last["at"]) if last.get("at") else None
        if at and now - at < cooldown and not (a.kind == "trend" and a.score >= float(last.get("score", 0)) + 10):
            continue
        out.append(a)
    out.sort(key=lambda a: ({"trend": 0, "watchlist": 1, "source": 2}.get(a.kind, 3), -a.score))
    return out[: int(cfg.get("max_per_run", 10))]


def mark_sent(alerts: list[Alert], now: datetime | None = None) -> None:
    from trending_agent.storage.db import get_state
    state = get_state()
    now = now or datetime.now(UTC)
    for a in alerts:
        state.set(f"alert:{a.key}", {"at": now.isoformat(), "score": a.score})


# ------------------------------------------------------------------ sending --

def _discord(client: httpx.Client, alerts: list[Alert]) -> None:
    for i in range(0, len(alerts), 10):                       # Discord: max 10 embeds per message
        embeds = [{"title": a.title[:256], "description": (a.body + ("\n" + "\n".join(a.links[:3]) if a.links else ""))[:4000],
                   "color": a.color, **({"url": a.links[0]} if a.links else {})} for a in alerts[i:i + 10]]
        client.post(secret("DISCORD_WEBHOOK_URL"), json={"username": "Uncle Jay Knows", "embeds": embeds}).raise_for_status()


def _slack(client: httpx.Client, alerts: list[Alert]) -> None:
    text = "\n\n".join(f"*{a.title}*\n{a.body}" + ("\n" + "\n".join(f"<{u}>" for u in a.links[:3]) if a.links else "")
                       for a in alerts)
    client.post(secret("SLACK_WEBHOOK_URL"), json={"text": text[:39000]}).raise_for_status()


def _ntfy(client: httpx.Client, alerts: list[Alert]) -> None:
    server = (secret("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    for a in alerts:
        headers = {"Title": a.title.encode("ascii", "ignore").decode().strip() or "Uncle Jay Knows",
                   "Tags": {"trend": "fire", "watchlist": "eyes", "source": "warning"}.get(a.kind, "bell"),
                   "Priority": "high" if a.kind == "trend" and a.score >= 90 else "default"}
        if a.links:
            headers["Click"] = a.links[0]
        client.post(f"{server}/{secret('NTFY_TOPIC')}", content=a.body.encode("utf-8"), headers=headers).raise_for_status()


def _email(alerts: list[Alert]) -> None:
    msg = EmailMessage()
    msg["Subject"] = alerts[0].title if len(alerts) == 1 else f"Uncle Jay Knows: {len(alerts)} alerts"
    msg["From"] = secret("ALERT_EMAIL_FROM") or secret("SMTP_USER")
    msg["To"] = secret("ALERT_EMAIL_TO")
    msg.set_content("\n\n".join(a.text for a in alerts) + "\n\n-- Uncle Jay Knows")
    port = int(secret("SMTP_PORT") or 587)
    smtp_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_cls(secret("SMTP_HOST"), port, timeout=30) as s:
        if port != 465:
            s.starttls()
        if secret("SMTP_USER"):
            s.login(secret("SMTP_USER"), secret("SMTP_PASSWORD"))
        s.send_message(msg)


def send_alerts(alerts: list[Alert], client: httpx.Client | None = None, mark: bool = True) -> dict[str, str]:
    """Send to every configured channel. Returns {channel: "ok" | "error: ..."}; never raises."""
    if not alerts:
        return {}
    chans = channels()
    if not chans:
        log.info("%d alerts, but no alert channel is set up in .env", len(alerts))
        return {}
    own = client is None
    client = client or httpx.Client(timeout=20)
    results: dict[str, str] = {}
    try:
        for ch in chans:
            try:
                if ch == "email":
                    _email(alerts)
                else:
                    {"discord": _discord, "slack": _slack, "ntfy": _ntfy}[ch](client, alerts)
                results[ch] = "ok"
            except Exception as e:  # noqa: BLE001 - logged and reported
                results[ch] = f"error: {type(e).__name__}: {e}"[:200]
                log.warning("alert via %s failed: %s", ch, e)
    finally:
        if own:
            client.close()
    if mark and any(v == "ok" for v in results.values()):
        mark_sent([a for a in alerts if a.kind != "test"])
    log.info("sent %d alerts: %s", len(alerts), results)
    return results


def test_alert() -> Alert:
    return Alert("test", "test", "✅ Uncle Jay Knows test alert", "If you can read this, alerts are working.",
                 0, ["https://github.com"], 0x2F9E44)
