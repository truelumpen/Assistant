"""Telegram: the assistant can message the user through a Telegram bot, when asked.

Linking an account:
1. The user clicks Connect; we make a one-time code and open t.me/<bot>?start=<code>.
2. In Telegram they press Start, which sends "/start <code>" to the bot.
3. A background task reading the bot's messages matches the code to the user
   and saves their chat id. From then on the bot can write to them.
"""

import asyncio
import logging
import secrets
import time

import httpx

from app.config import settings
from app.plugins import store
from app.tools.base import Tool

log = logging.getLogger(__name__)

CODE_TTL = 600  # seconds a link code stays valid
_codes: dict[str, tuple[int, float]] = {}  # code -> (user id, expiry time)


def api_url(method: str) -> str:
    return f"https://api.telegram.org/bot{settings.telegram_bot_token}/{method}"


def link_url(user_id: int) -> str:
    code = secrets.token_urlsafe(12)
    _codes[code] = (user_id, time.time() + CODE_TTL)
    return f"https://t.me/{settings.telegram_bot_username}?start={code}"


class TelegramError(RuntimeError):
    """Telegram's answer, without the request URL: that URL holds the bot token,
    and httpx's own errors quote it (and tool errors reach the model and the user)."""


async def send(chat_id: int, text: str) -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            resp = await client.post(api_url("sendMessage"), json={"chat_id": chat_id, "text": text[:4096]})
        except httpx.HTTPError as exc:
            raise TelegramError(f"Telegram is unreachable ({type(exc).__name__})") from None
    if resp.is_error:
        reason = resp.json().get("description", "") if "json" in resp.headers.get("content-type", "") else ""
        raise TelegramError(f"Telegram refused the message ({resp.status_code} {reason})".strip())


async def handle_update(update: dict) -> None:
    message = update.get("message") or {}
    text = message.get("text", "")
    if not text.startswith("/start ") or not text[7:].strip():
        return
    code = text[7:].strip()
    user_id, expires = _codes.pop(code, (None, 0))
    chat_id = message["chat"]["id"]
    if user_id is None or expires < time.time():
        await send(chat_id, "That link has expired. Press Connect in Settings › Plugins again.")
        return
    store.save_credentials(user_id, "telegram", {"chat_id": chat_id})
    await send(chat_id, "Connected to Assistant ✅ I'll only message you here when you ask me to.")


async def poll_forever() -> None:
    """Long-polls Telegram for new bot messages. Runs for the life of the app."""
    offset = 0
    async with httpx.AsyncClient(timeout=40) as client:
        while True:
            try:
                resp = await client.get(api_url("getUpdates"), params={"offset": offset, "timeout": 30})
                for update in resp.json().get("result", []):
                    offset = update["update_id"] + 1  # tells Telegram this one is handled
                    await handle_update(update)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Not log.exception: httpx errors quote the URL, which holds the bot token.
                log.warning("Telegram polling failed (%s); retrying", type(exc).__name__)
                await asyncio.sleep(5)


async def telegram_send(user: dict, text: str) -> str:
    creds = store.credentials(user["id"], "telegram")
    if creds is None:
        raise RuntimeError("Telegram isn't connected. Ask the user to connect it in Settings › Plugins.")
    await send(creds["chat_id"], text)
    return "Sent."


TOOLS = [
    Tool(
        name="telegram_send",
        description="Send the user a message on Telegram. Only when they ask for it.",
        parameters={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        run=telegram_send,
        label=lambda args: "Messaging you on Telegram",
        risky=True,
    ),
]
