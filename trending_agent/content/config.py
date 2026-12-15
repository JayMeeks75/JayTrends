"""
trending_agent/content/config.py

config/content.yaml -> ContentConfig (defaults for anything left out).

    from trending_agent.content.config import load_content_config
    cfg = load_content_config()
    cfg.formats_for("search")        # ['blog', 'youtube']
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

FORMATS = ("thread", "blog", "youtube", "short", "newsletter")
CHANNELS = ("bluesky", "mastodon", "wordpress", "discord")

DEFAULT_ANGLE_FORMATS = {
    "search": ["blog", "youtube"], "news": ["thread", "blog"], "conversation": ["thread"],
    "policy": ["blog", "newsletter"], "shopping": ["blog", "thread"], "developer": ["thread", "blog"],
    "research": ["blog", "thread"], "market": ["newsletter", "thread"], "culture": ["short", "thread"],
    "jobs": ["blog", "newsletter"], "local": ["thread"],
}
DEFAULT_FORMATS = {
    "thread": {"posts": [3, 5], "max_chars": 300},
    "blog": {"words": [600, 900]},
    "youtube": {"words": [2000, 3500], "titles": 3},
    "short": {"seconds": 45, "words": [90, 140]},
    "newsletter": {"words": [120, 180]},
}
DEFAULT_CHANNELS = {"thread": ["bluesky", "mastodon"], "blog": ["wordpress"], "newsletter": ["discord"],
                    "youtube": [], "short": []}
DEFAULT_TOKENS = {"thread": 700, "blog": 1600, "youtube": 5200, "short": 400, "newsletter": 450}


class ContentLLM(BaseModel):
    temperature: float = 0.5
    max_tokens: dict[str, int] = Field(default_factory=lambda: dict(DEFAULT_TOKENS))


class ContentConfig(BaseModel):
    enabled: bool = True
    max_per_day: int = Field(3, ge=0, le=50)
    min_score: float = 40.0
    outlooks: list[str] = Field(default_factory=lambda: ["growing", "accelerating"])
    allow_provisional: bool = False
    cooldown_days: int = Field(7, ge=0)
    max_formats_per_trend: int = Field(2, ge=1, le=5)
    require_approval: bool = True
    blocked_topics: list[str] = Field(default_factory=list)
    angle_formats: dict[str, list[str]] = Field(default_factory=lambda: dict(DEFAULT_ANGLE_FORMATS))
    prefer_performance: bool = True
    formats: dict[str, dict[str, Any]] = Field(default_factory=lambda: dict(DEFAULT_FORMATS))
    format_channels: dict[str, list[str]] = Field(default_factory=lambda: dict(DEFAULT_CHANNELS))
    publish: dict[str, dict[str, Any]] = Field(default_factory=dict)
    llm: ContentLLM = Field(default_factory=ContentLLM)

    def formats_for(self, angle: str) -> list[str]:
        out = [f for f in self.angle_formats.get(angle) or self.angle_formats.get("news") or ["thread"]
               if f in FORMATS]
        return out or ["thread"]

    def spec(self, fmt: str) -> dict[str, Any]:
        return {**DEFAULT_FORMATS.get(fmt, {}), **(self.formats.get(fmt) or {})}

    def channel_on(self, channel: str) -> bool:
        return bool((self.publish.get(channel) or {}).get("enabled"))

    def channel_opts(self, channel: str) -> dict[str, Any]:
        return dict(self.publish.get(channel) or {})

    def tokens(self, fmt: str) -> int:
        return int(self.llm.max_tokens.get(fmt) or DEFAULT_TOKENS.get(fmt, 800))


def load_content_config(data: dict | None = None) -> ContentConfig:
    if data is None:
        from trending_agent.core.config import load_yaml
        data = load_yaml("content", default={}) or {}
    data = dict(data)
    for key, default in (("formats", DEFAULT_FORMATS), ("angle_formats", DEFAULT_ANGLE_FORMATS),
                         ("format_channels", DEFAULT_CHANNELS)):
        data[key] = {**default, **(data.get(key) or {})}
    return ContentConfig(**data)
