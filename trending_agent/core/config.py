"""
trending_agent/core/config.py

Load YAML config + .env.

    from trending_agent.core.config import get_settings, load_sources, load_yaml, secret

    settings = get_settings()                 # config/settings.yaml merged over defaults
    sources  = load_sources()                 # every enabled source in config/sources/*.yaml
    weights  = load_yaml("scoring")           # config/scoring.yaml as a dict
    token    = secret("GITHUB_TOKEN")         # value from .env ("" if blank)

Source YAML format (config/sources/<category>.yaml is a list):

    - id: hackernews_top
      type: hackernews            # registry key -> collector class
      enabled: true
      tier: FREE-API
      schedule: "every 15m"
      auth_env: []                # env var names this source needs
      rate_limit: { per_minute: 30 }
      params: { list: topstories, limit: 100 }
      weight: 1.0
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

from trending_agent.core.models import Category

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
SOURCES_DIR = CONFIG_DIR / "sources"

load_dotenv(ROOT / ".env")

TIERS = {"FREE-API", "PAID-API", "APPROVAL", "FEED", "SCRAPE"}


class ConfigError(Exception):
    """Bad or missing configuration."""


# ------------------------------------------------------------------ helpers --

def secret(name: str) -> str:
    """Value of an env var from .env / the environment, stripped ("" if unset)."""
    return os.getenv(name, "").strip()


def load_yaml(name: str | Path, default: Any = None) -> Any:
    """Load config/<name>.yaml (or a full path). Empty/missing file -> default."""
    path = Path(name)
    if not path.suffix:
        path = CONFIG_DIR / f"{name}.yaml"
    elif not path.is_absolute():
        path = CONFIG_DIR / path
    if not path.exists():
        return {} if default is None else default
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML - {e}") from e
    if data is None:
        return {} if default is None else default
    return data


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


# ----------------------------------------------------------------- settings --

class Paths(BaseModel):
    data_dir: Path = Path("data")
    raw_dir: Path = Path("data/raw")
    db_path: Path = Path("data/db/trending.duckdb")
    state_db: Path = Path("data/db/state.sqlite")
    reports_dir: Path = Path("data/reports")
    logs_dir: Path = Path("data/logs")

    def resolved(self) -> Paths:
        return Paths(**{k: (v if v.is_absolute() else ROOT / v) for k, v in self.model_dump().items()})


class HttpSettings(BaseModel):
    timeout: float = 20.0
    max_retries: int = Field(3, ge=0, le=10)
    backoff_base: float = 1.5
    rate_limit_wait: float = Field(10.0, ge=0)   # minimum wait after a 429 with no Retry-After (doubles per retry)
    user_agent: str = "trending-agent/0.1"


class Thresholds(BaseModel):
    z_min: float = 3.0
    min_count: int = 5
    new_term_min_sources: int = 3
    baseline_buckets: int = 28
    alert_score: float = 80.0
    alert_watchlist_z: float = 4.0


class Settings(BaseModel):
    model_config = ConfigDict(extra="allow")

    log_level: str = "INFO"
    timezone: str = "America/New_York"
    default_schedule: str = "every 1h"
    raw_retention_days: int = 90
    top_n: int = 25
    min_trends: int = Field(10, ge=0, le=200)   # report floor: fill with runner-ups (◇) when fewer pass
    report_min_score: float = Field(15.0, ge=0)  # hide re-scored trends that have died down below this
    paths: Paths = Field(default_factory=Paths)
    http: HttpSettings = Field(default_factory=HttpSettings)
    thresholds: Thresholds = Field(default_factory=Thresholds)

    @property
    def user_agent(self) -> str:
        email = secret("CONTACT_EMAIL")
        return f"{self.http.user_agent} ({email})" if email else self.http.user_agent


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Settings from config/settings.yaml over defaults; paths resolved + created."""
    raw = load_yaml("settings")
    if not isinstance(raw, dict):
        raise ConfigError("config/settings.yaml must be a mapping")
    s = Settings(**_deep_merge(Settings().model_dump(mode="json"), raw))
    s.paths = s.paths.resolved()
    for p in (s.paths.data_dir, s.paths.raw_dir, s.paths.reports_dir, s.paths.logs_dir):
        p.mkdir(parents=True, exist_ok=True)
    s.paths.db_path.parent.mkdir(parents=True, exist_ok=True)
    return s


# ------------------------------------------------------------------ sources --

class RateLimit(BaseModel):
    per_second: float | None = None
    per_minute: float | None = None
    per_hour: float | None = None
    per_day: float | None = None
    burst: float | None = None       # requests allowed back-to-back; 1 = evenly spaced (default: up to 10)


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="allow", use_enum_values=True)  # collector-specific keys allowed

    id: str
    type: str
    category: Category
    enabled: bool = True
    tier: str = "FREE-API"
    schedule: str | None = None
    auth_env: list[str] = Field(default_factory=list)
    rate_limit: RateLimit = Field(default_factory=RateLimit)
    params: dict[str, Any] = Field(default_factory=dict)
    url: str | None = None
    weight: float = Field(1.0, ge=0, le=5)
    timeout: float | None = None
    region: str = "global"
    lang: str | None = None

    @field_validator("auth_env", mode="before")
    @classmethod
    def _listify(cls, v):
        if v is None:
            return []
        return [v] if isinstance(v, str) else v

    @field_validator("tier")
    @classmethod
    def _tier(cls, v: str) -> str:
        v = v.upper()
        if v not in TIERS:
            raise ValueError(f"tier must be one of {sorted(TIERS)}")
        return v

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("id may contain only letters, digits, _ and -")
        return v

    def missing_keys(self) -> list[str]:
        return [k for k in self.auth_env if not secret(k)]

    @property
    def ready(self) -> bool:
        return self.enabled and not self.missing_keys()

    def key(self, name: str) -> str:
        return secret(name)


def load_sources(
    category: str | None = None,
    enabled_only: bool = True,
    source_id: str | None = None,
) -> list[SourceConfig]:
    """All sources from config/sources/*.yaml. Category defaults to the file name."""
    found: list[SourceConfig] = []
    seen: dict[str, Path] = {}
    for path in sorted(SOURCES_DIR.glob("*.yaml")):
        entries = load_yaml(path, default=[])
        if not isinstance(entries, list):
            raise ConfigError(f"{path.name}: must be a YAML list of sources")
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ConfigError(f"{path.name} item {i}: must be a mapping")
            entry.setdefault("category", path.stem)
            try:
                cfg = SourceConfig(**entry)
            except Exception as e:
                raise ConfigError(f"{path.name} item {i} ({entry.get('id', '?')}): {e}") from e
            if cfg.id in seen:
                raise ConfigError(f"duplicate source id '{cfg.id}' in {path.name} and {seen[cfg.id].name}")
            seen[cfg.id] = path
            found.append(cfg)

    if source_id:
        found = [s for s in found if s.id == source_id]
        if not found:
            raise ConfigError(f"no source with id '{source_id}'")
    if category:
        found = [s for s in found if s.category == category]
    if enabled_only:
        found = [s for s in found if s.enabled]
    return found
