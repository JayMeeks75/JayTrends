"""
trending_agent/collectors/telegram.py

Public Telegram channels (news, crypto, regional) via the official API with Telethon.
Free, but needs your own API id/hash (my.telegram.org -> API development tools) and a
one-time login with your phone number.

    pip install -e ".[sources]"                    # installs telethon
    python -m trending_agent.collectors.telegram login   # once: enter phone + code; creates data/db/telegram.session

    - id: telegram_channels
      type: telegram
      enabled: false
      schedule: "every 30m"
      auth_env: [TELEGRAM_API_ID, TELEGRAM_API_HASH]
      params:
        channels: [durov, bbcnews, cnnbrk]   # public @usernames only
        per_channel: 50                      # newest messages read per run

Only public channel posts are read (never private chats or groups). Message text and
view counts are stored with a t.me link to the public post; no user data.
The last message id per channel is remembered, so each post is read once.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from trending_agent.collectors.base import BaseCollector
from trending_agent.core.config import get_settings, secret
from trending_agent.core.models import Signal
from trending_agent.core.registry import register


def session_path() -> Path:
    return Path(get_settings().paths.db_path).parent / "telegram"


def _client():
    try:
        from telethon import TelegramClient
    except ImportError as e:
        raise RuntimeError('telethon is not installed: pip install -e ".[sources]"') from e
    api_id, api_hash = secret("TELEGRAM_API_ID"), secret("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        raise RuntimeError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in .env")
    return TelegramClient(str(session_path()), int(api_id), api_hash)


@register("telegram")
class TelegramCollector(BaseCollector):
    def read_channel(self, channel: str, min_id: int, limit: int) -> list[dict]:
        """Newest public posts after min_id as dicts. Tests replace this."""
        async def go():
            client = _client()
            await client.connect()
            try:
                if not await client.is_user_authorized():
                    raise RuntimeError("not logged in: run `python -m trending_agent.collectors.telegram login`")
                msgs = []
                async for m in client.iter_messages(channel, limit=limit, min_id=min_id):
                    msgs.append({"id": m.id, "text": m.message or "", "date": m.date, "views": m.views or 0,
                                 "forwards": m.forwards or 0})
                return msgs
            finally:
                await client.disconnect()
        self.requests += 1
        return asyncio.run(go())

    def fetch(self) -> list[Signal]:
        limit = int(self.params.get("per_channel", 50))
        out: list[Signal] = []
        for channel in self.params.get("channels", []):
            channel = channel.lstrip("@")
            last = int(self.kv_get(f"last:{channel}") or 0)
            msgs = self.read_channel(channel, last, limit)
            for m in msgs:
                text = (m.get("text") or "").strip()
                if len(text) < 20:
                    continue
                first_line = text.splitlines()[0][:200]
                out.append(self.signal(
                    native_id=f"{channel}:{m['id']}", url=f"https://t.me/{channel}/{m['id']}",
                    title=first_line, text=text, published_at=m.get("date"),
                    metrics={"views": m.get("views") or 0, "shares": m.get("forwards") or 0}))
            if msgs:
                self.kv_set(f"last:{channel}", max(int(m["id"]) for m in msgs))
        return out


def login() -> None:
    """Interactive one-time login; stores the session file next to the database."""
    import telethon.sync  # noqa: F401  (lets the client be used without asyncio)
    client = _client()
    client.start()                     # prompts for phone, code (and 2FA password if set)
    print(f"Logged in. Session saved to {session_path()}.session")
    client.disconnect()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "login":
        login()
    else:
        print("usage: python -m trending_agent.collectors.telegram login")
