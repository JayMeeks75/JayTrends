"""
trending_agent/collectors/package_registries.py

Download/pull counts for packages you care about: npm, PyPI, crates.io, Docker Hub.
No keys. One signal per package per day; the package name is the term.

    - id: npm_downloads
      type: package_registry
      title_is_term: true
      dedupe: id
      schedule: "daily 08:00"
      params:
        registry: npm                # npm | pypi | crates | docker
        packages_from: npm_packages  # a list in config/watchlists.yaml
        packages: [extra, names]     # added to that list

metrics:
  downloads        last day (npm, pypi), recent 90 days (crates), total pulls (docker)
  downloads_week   last week (pypi), recent (crates)
  growth           change vs the previous run's value, as a fraction (0.25 = +25%)

For docker, use "library/python" for official images or "owner/name".
"""
from __future__ import annotations

from typing import Any

import httpx

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.models import Signal
from trending_agent.core.registry import register

APIS = {
    "npm": ("https://api.npmjs.org/downloads/point/last-day/{name}", "https://www.npmjs.com/package/{name}"),
    "pypi": ("https://pypistats.org/api/packages/{name}/recent", "https://pypi.org/project/{name}/"),
    "crates": ("https://crates.io/api/v1/crates/{name}", "https://crates.io/crates/{name}"),
    "docker": ("https://hub.docker.com/v2/repositories/{name}/", "https://hub.docker.com/r/{name}"),
}


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@register("package_registry")
class PackageRegistryCollector(BaseCollector):
    def packages(self) -> list[str]:
        p = self.params
        names = self.watchlist(p["packages_from"]) if p.get("packages_from") else []
        for n in p.get("packages", []) or []:
            if n not in names:
                names.append(str(n))
        return names

    def fetch(self) -> list[Signal]:
        reg = self.params.get("registry", "npm")
        if reg not in APIS:
            raise ValueError(f"params.registry must be one of {sorted(APIS)}")
        names = self.packages()
        if not names:
            raise ValueError("no packages: set params.packages or params.packages_from")
        out: list[Signal] = []
        failed: list[str] = []
        for name in names:
            api, page = APIS[reg]
            if reg == "docker" and "/" not in name:
                name = f"library/{name}"
            try:
                data = self.get_json(api.format(name=name))
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    self.log.warning("%s package not found: %s", reg, name)
                    continue
                failed.append(f"{name}: HTTP {e.response.status_code}")
                continue
            except Exception as e:  # noqa: BLE001 - one package must not sink the rest
                failed.append(f"{name}: {type(e).__name__}: {e}")
                continue
            metrics = self._metrics(reg, data)
            if metrics is None:
                continue
            prev = self.kv_get(f"{reg}:{name}")
            if prev and prev.get("downloads"):
                metrics["growth"] = round((metrics["downloads"] - prev["downloads"]) / prev["downloads"], 4)
            self.kv_set(f"{reg}:{name}", {"downloads": metrics["downloads"], "day": self.today()})
            label = name.removeprefix("library/")
            out.append(self.signal(
                native_id=f"{reg}:{name}:{self.today()}",
                url=(f"https://hub.docker.com/_/{label}" if reg == "docker" and name.startswith("library/")
                     else page.format(name=name)),
                title=label,
                text=self._text(reg, data),
                lang="en",
                metrics=metrics,
            ))
        if failed:
            if not out:
                raise RuntimeError(f"all {len(failed)} packages failed: {'; '.join(failed[:3])}")
            self.log.warning("%d packages failed: %s", len(failed), "; ".join(failed[:5]))
        return out

    @staticmethod
    def _metrics(reg: str, d: dict) -> dict[str, float] | None:
        if reg == "npm":
            return {"downloads": _num(d.get("downloads"))} if "downloads" in d else None
        if reg == "pypi":
            data = d.get("data") or {}
            return {"downloads": _num(data.get("last_day")), "downloads_week": _num(data.get("last_week"))} if data else None
        if reg == "crates":
            c = d.get("crate") or {}
            return {"downloads": _num(c.get("recent_downloads")), "downloads_total": _num(c.get("downloads"))} if c else None
        if reg == "docker":
            return {"downloads": _num(d.get("pull_count")), "stars": _num(d.get("star_count"))} if "pull_count" in d else None
        return None

    @staticmethod
    def _text(reg: str, d: dict) -> str:
        if reg == "crates":
            return (d.get("crate") or {}).get("description") or ""
        if reg == "docker":
            return d.get("description") or ""
        return ""
