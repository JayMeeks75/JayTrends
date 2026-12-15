"""
trending_agent/core/models.py

Pydantic schemas: Signal, TermObservation, Trend.
Every collector returns list[Signal]; everything downstream works on these.
"""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_TEXT = 2000  # chars kept per signal body


def utcnow() -> datetime:
    return datetime.now(UTC)


def make_id(*parts: str) -> str:
    """Stable sha1 id from parts, e.g. make_id('reddit', url)."""
    return hashlib.sha1("|".join(p or "" for p in parts).encode("utf-8")).hexdigest()


def _to_utc(v: datetime | None) -> datetime | None:
    if v is None:
        return None
    return v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)


class Category(str, Enum):
    SEARCH = "search"
    SOCIAL = "social"
    NEWS = "news"
    COMMERCE = "commerce"
    CHARTS = "charts"
    DEVELOPER = "developer"
    ACADEMIC = "academic"
    FINANCE = "finance"
    GOVERNMENT = "government"
    JOBS_ECONOMY = "jobs_economy"
    LOCAL_EVENTS = "local_events"
    REVIEWS = "reviews"


class Lifecycle(str, Enum):
    EMERGING = "emerging"
    RISING = "rising"
    PEAKING = "peaking"
    FADING = "fading"


class _Base(BaseModel):
    model_config = ConfigDict(use_enum_values=True, validate_default=True, extra="ignore", str_strip_whitespace=True)


class Signal(_Base):
    """One item from one source (a post, article, repo, chart entry...)."""

    id: str
    source: str                                  # "reddit", "gdelt", "github"
    category: Category
    fetched_at: datetime = Field(default_factory=utcnow)
    published_at: datetime | None = None
    title: str = ""
    text: str = ""
    url: str = ""
    lang: str = "und"                            # ISO 639-1, "und" = unknown
    region: str = "global"                       # ISO country code or "global"
    metrics: dict[str, float] = Field(default_factory=dict)  # score, comments, views, stars
    raw_ref: str = ""                            # pointer into the raw store

    @field_validator("fetched_at", "published_at")
    @classmethod
    def _utc(cls, v: datetime | None) -> datetime | None:
        return _to_utc(v)

    @field_validator("text")
    @classmethod
    def _truncate(cls, v: str) -> str:
        return v[:MAX_TEXT]

    @classmethod
    def build(cls, source: str, category: Category | str, native_id: str = "", url: str = "", **kw) -> Signal:
        """Create a Signal with its id derived from source + native id (or url)."""
        return cls(id=make_id(source, native_id or url), source=source, category=category, url=url, **kw)


class TermObservation(_Base):
    """Count of one term in one time bucket from one source."""

    term_id: str
    source: str
    bucket_start: datetime
    count: int = Field(default=0, ge=0)
    weighted_count: float = Field(default=0.0, ge=0)
    sample_signal_ids: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("bucket_start")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return _to_utc(v)


class Trend(_Base):
    """A scored, confirmed trend (one or more clustered terms)."""

    trend_id: str
    label: str
    terms: list[str] = Field(default_factory=list)
    first_seen: datetime
    last_seen: datetime = Field(default_factory=utcnow)
    lifecycle_stage: Lifecycle = Lifecycle.EMERGING
    score: float = Field(default=0.0, ge=0, le=100)
    max_z: float = 0.0
    velocity: float = 0.0
    sources: list[str] = Field(default_factory=list)
    categories: list[Category] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    summary: str = ""
    evidence_urls: list[str] = Field(default_factory=list)
    # v0.2: how it was found and where it is heading (stored in trend_meta, not in trends)
    detector: str = "spike"            # spike | new | tracked | coldstart | breakout
    provisional: bool = False          # judged on a borrowed baseline (source history still filling in)
    forecast: dict = Field(default_factory=dict)   # see detection/forecast.py
    signals: dict = Field(default_factory=dict)    # extra numbers: lift, momentum, spread path ...

    @field_validator("first_seen", "last_seen")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return _to_utc(v)

    @property
    def category_count(self) -> int:
        return len(set(self.categories))
