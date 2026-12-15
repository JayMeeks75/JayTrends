"""
trending_agent/collectors/github.py

GitHub search + star velocity.

Finds recently created repos gaining stars fast. GitHub has no "trending" API,
so this searches repos created in the last N days, sorted by stars, and works
out velocity two ways:
  stars_per_day   = stars / age in days
  stars_delta     = stars gained since this repo was last seen (stored in state.sqlite)
  stars_delta_ph  = that gain per hour

    - id: github_new_repos
      type: github
      auth_env: [GITHUB_TOKEN]
      rate_limit: { per_minute: 25 }     # search API: 30/min with a token
      params:
        created_within_days: 7
        min_stars: 20
        per_page: 100                    # max 100
        pages: 3                         # search returns at most 1000 results
        queries: ["topic:llm", "language:rust"]   # optional extra searches (same date window)
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register
from trending_agent.processing.normalize import to_utc

API = "https://api.github.com/search/repositories"
STATE_PREFIX = "github:stars:"


@register("github")
class GitHubCollector(BaseCollector):
    state = None  # tests can inject a StateStore

    def _state(self):
        if self.state is None:
            from trending_agent.storage.db import get_state
            type(self).state = get_state()
        return self.state

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.key('GITHUB_TOKEN')}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def fetch(self) -> list[Signal]:
        p = self.params
        days = int(p.get("created_within_days", 7))
        min_stars = int(p.get("min_stars", 20))
        per_page = min(100, int(p.get("per_page", 100)))
        pages = min(10, int(p.get("pages", 3)))
        since = (datetime.now(UTC) - timedelta(days=days)).date().isoformat()
        base_q = f"created:>={since} stars:>={min_stars}"
        queries = [base_q] + [f"{base_q} {q}" for q in p.get("queries", [])]

        repos: dict[int, dict[str, Any]] = {}
        for q in queries:
            for page in range(1, pages + 1):
                resp = self.get(API, headers=self._headers(),
                                params={"q": q, "sort": "stars", "order": "desc",
                                        "per_page": per_page, "page": page})
                items = resp.json().get("items", [])
                for r in items:
                    repos.setdefault(r["id"], r)
                remaining = resp.headers.get("X-RateLimit-Remaining")
                if len(items) < per_page:
                    break
                if remaining is not None and int(remaining) <= 1:
                    self.log.warning("search rate limit nearly used up; stopping early")
                    break
        return [self._to_signal(r) for r in repos.values()]

    def _to_signal(self, r: dict[str, Any]) -> Signal:
        now = datetime.now(UTC)
        created = to_utc(r.get("created_at")) or now
        age_days = max((now - created).total_seconds() / 86400, 1 / 24)
        stars = int(r.get("stargazers_count", 0))

        state = self._state()
        key = f"{STATE_PREFIX}{r['id']}"
        prev = state.get(key)
        delta = delta_ph = 0.0
        if prev:
            hours = max((now - datetime.fromisoformat(prev["at"])).total_seconds() / 3600, 1 / 60)
            delta = float(stars - prev["stars"])
            delta_ph = delta / hours
        state.set(key, {"stars": stars, "at": now.isoformat()})

        topics = r.get("topics") or []
        lang = r.get("language") or ""
        text_parts = [r.get("description") or ""]
        if topics:
            text_parts.append("Topics: " + ", ".join(topics))
        if lang:
            text_parts.append(f"Language: {lang}")

        return self.signal(
            native_id=f"{r['id']}:{now:%Y-%m-%d}",   # one observation per repo per day
            url=r.get("html_url", ""),
            title=r.get("full_name", ""),
            text="\n".join(t for t in text_parts if t),
            published_at=created,
            lang="en",
            metrics={
                "stars": stars,
                "forks": r.get("forks_count", 0),
                "watchers": r.get("watchers_count", 0),
                "open_issues": r.get("open_issues_count", 0),
                "age_days": round(age_days, 2),
                "stars_per_day": round(stars / age_days, 2),
                "stars_delta": delta,
                "stars_delta_ph": round(delta_ph, 2),
            },
        )
