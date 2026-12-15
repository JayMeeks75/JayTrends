"""
trending_agent/core/registry.py

Map source 'type' -> collector class.

Collectors register themselves:

    from trending_agent.core.registry import register

    @register("hackernews")
    class HackerNewsCollector(BaseCollector):
        ...

Then anything can build a collector straight from config:

    from trending_agent.core.registry import build, autodiscover
    autodiscover()                     # imports every module in collectors/
    collector = build(source_cfg)      # SourceConfig -> collector instance
"""
from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING, Any

from trending_agent.core.logging_setup import get_logger

if TYPE_CHECKING:
    from trending_agent.collectors.base import BaseCollector
    from trending_agent.core.config import SourceConfig

log = get_logger(__name__)

_REGISTRY: dict[str, type[BaseCollector]] = {}
_discovered = False


class UnknownSourceType(KeyError):
    pass


def register(type_name: str):
    """Class decorator: @register('rss')."""
    key = type_name.strip().lower()

    def deco(cls):
        existing = _REGISTRY.get(key)
        if existing is not None and existing is not cls:
            raise ValueError(f"collector type '{key}' already registered by {existing.__name__}")
        cls.type_name = key
        _REGISTRY[key] = cls
        return cls

    return deco


def autodiscover(package: str = "trending_agent.collectors") -> list[str]:
    """Import every module in the collectors package so @register runs. Returns failures."""
    global _discovered
    failed: list[str] = []
    pkg = importlib.import_module(package)
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name.startswith("_"):
            continue
        name = f"{package}.{mod.name}"
        try:
            importlib.import_module(name)
        except Exception as e:  # noqa: BLE001 - one broken collector must not stop the rest
            log.warning("could not import %s: %s", name, e)
            failed.append(name)
    _discovered = True
    return failed


def get(type_name: str) -> type[BaseCollector]:
    if not _discovered:
        autodiscover()
    key = type_name.strip().lower()
    try:
        return _REGISTRY[key]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY)) or "none"
        raise UnknownSourceType(f"no collector for type '{type_name}' (known: {known})") from None


def build(cfg: SourceConfig, **kwargs: Any) -> BaseCollector:
    """Instantiate the collector for a SourceConfig."""
    return get(cfg.type)(cfg, **kwargs)


def types() -> list[str]:
    if not _discovered:
        autodiscover()
    return sorted(_REGISTRY)


def clear() -> None:
    """Reset (tests)."""
    global _discovered
    _REGISTRY.clear()
    _discovered = False
