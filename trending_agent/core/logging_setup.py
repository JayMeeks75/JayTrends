"""
trending_agent/core/logging_setup.py

Rotating file + console logging.

    from trending_agent.core.logging_setup import setup_logging, get_logger
    setup_logging()                 # once, at program start (cli.py)
    log = get_logger(__name__)
    log.info("collected %d signals", n)

File: data/logs/trending_agent.log (5 MB x 5 backups, DEBUG and up)
Console: rich-formatted, level from config/settings.yaml (default INFO)
"""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.logging import RichHandler

from trending_agent.core.progress import console

LOGGER_NAME = "trending_agent"
LOG_FILE = "trending_agent.log"
FILE_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
NOISY = ("httpx", "httpcore", "apscheduler", "urllib3", "asyncio")

_configured = False

# Secrets that ride in URLs or messages: api-key=..., token=..., Bearer ...
_SECRET_RE = re.compile(
    r"(?i)\b((?:api[-_]?key|apikey|key|token|access[-_]?token|client[-_]?secret|secret|app[-_]?key|"
    r"app[-_]?id|password|passwd|sig|signature)=)[^&\s'\"<>]+")
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")


def redact(text: str) -> str:
    """Hide credentials in a URL or message: 'api-key=abc123' -> 'api-key=***'."""
    if not text:
        return text
    return _BEARER_RE.sub(r"\1***", _SECRET_RE.sub(r"\1***", str(text)))


class RedactingFormatter(logging.Formatter):
    """Formatter that scrubs secrets from the whole line, tracebacks included."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class RedactFilter(logging.Filter):
    """Scrubs the message before any handler (the console one included) formats it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not kill logging
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        return True


def setup_logging(level: str | None = None, log_dir: Path | None = None, quiet: bool = False) -> logging.Logger:
    """Configure logging once; later calls only change the console level."""
    global _configured
    root = logging.getLogger(LOGGER_NAME)

    if level is None or log_dir is None:
        from trending_agent.core.config import get_settings  # lazy: avoid import cycle
        s = get_settings()
        level = level or s.log_level
        log_dir = log_dir or s.paths.logs_dir

    console_level = logging.WARNING if quiet else getattr(logging, level.upper(), logging.INFO)

    if _configured:
        for h in root.handlers:
            if isinstance(h, RichHandler):
                h.setLevel(console_level)
        return root

    log_dir.mkdir(parents=True, exist_ok=True)
    root.setLevel(logging.DEBUG)
    root.propagate = False

    file_handler = RotatingFileHandler(
        log_dir / LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(RedactingFormatter(FILE_FORMAT))
    file_handler.addFilter(RedactFilter())

    console_handler = RichHandler(
        console=console, show_path=False, rich_tracebacks=True, markup=False, log_time_format="%H:%M:%S"
    )
    console_handler.setLevel(console_level)
    console_handler.addFilter(RedactFilter())

    root.addHandler(file_handler)
    root.addHandler(console_handler)

    for name in NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)

    _configured = True
    root.debug("logging started (console=%s, file=%s)", logging.getLevelName(console_level), log_dir / LOG_FILE)
    return root


def get_logger(name: str) -> logging.Logger:
    """Child logger under 'trending_agent' (pass __name__)."""
    if name == LOGGER_NAME or name.startswith(LOGGER_NAME + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")
