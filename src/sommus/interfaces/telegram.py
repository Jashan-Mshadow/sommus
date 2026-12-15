"""Telegram interface: text Sommus from anywhere.

The brain is untouched — this is another interface consuming the same event stream,
which is the whole point of keeping them separate.

Setup: talk to @BotFather on Telegram, /newbot, and put the token in .env as
TELEGRAM_BOT_TOKEN. The first message you send tells you your chat id; put that in
TELEGRAM_ALLOWED_IDS so nobody else can drive your laptop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Any

import httpx2

from sommus.brain.loop import Brain, Notice, TextDelta, ToolStarted, TurnDone
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy
from sommus.brain.pin import redact, split_pin
from sommus.brain.store import Store
from sommus.config import Config
from sommus.sleepmode import Sleep

API = "https://api.telegram.org"
MESSAGE_LIMIT = 4000  # Telegram's cap is 4096; leave room for the footer
POLL_SECONDS = 25
MAX_BACKOFF_SECONDS = 60


class TelegramError(Exception):
    """Setup problem worth stopping for."""


def credentials() -> tuple[str, set[int]]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise TelegramError(
            "No TELEGRAM_BOT_TOKEN in .env. Message @BotFather on Telegram, send /newbot, and paste the token."
        )
    allowed = {int(i) for i in os.environ.get("TELEGRAM_ALLOWED_IDS", "").replace(" ", "").split(",") if i.strip()}
    return token, allowed


def split(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Telegram rejects anything over ~4096 characters; break on newlines where possible."""
    chunks, remaining = [], text.strip()
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks or ["(no reply)"]


class Bot:
    def __init__(
        self, token: str, allowed: set[int], brain: Brain, store: Store, cfg: Config, sleep: Sleep | None = None
    ):
        self.sleep = sleep or Sleep(cfg.data_dir)
        self.http = httpx2.AsyncClient(base_url=f"{API}/bot{token}", timeout=POLL_SECONDS + 15)
        self.allowed = allowed
        self.brain = brain
        self.store = store
        self.cfg = cfg
        self.offset: int | None = None
        self.seen_strangers: set[int] = set()
        self.failures = 0  # polls failed in a row, for the backoff

    async def close(self) -> None:
        await self.http.aclose()

    async def call(self, method: str, **params: Any) -> Any:
        response = await self.http.post(f"/{method}", json=params)
        try:
            payload = response.json()
        except ValueError:  # a 502 page from a proxy, not Telegram's JSON
            raise TelegramError(f"Telegram answered {method} with HTTP {response.status_code}, not JSON") from None
        if not payload.get("ok"):
            raise TelegramError(f"Telegram rejected {method}: {payload.get('description')}")
        return payload["result"]

    async def whoami(self) -> str:
        return (await self.call("getMe"))["username"]

    async def say(
        self, chat: int, text: str, buttons: list[list[tuple[str, str]]] | None = None, silent: bool = False
    ) -> None:
        """Send `text`; `buttons` (rows of (label, callback data)) go under the last part, tapped via `button`.
        `silent`: delivered without a sound or vibration on his phone (night, hard sleep)."""
        chunks = split(text)
        for i, chunk in enumerate(chunks):
            extra: dict[str, Any] = {"disable_notification": True} if silent else {}
            if buttons and i == len(chunks) - 1:
                extra["reply_markup"] = {
                    "inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
                }
            await self.call("sendMessage", chat_id=chat, text=chunk, **extra)

    async def photo(
        self, chat: int, jpeg: bytes, caption: str, buttons: list[list[tuple[str, str]]] | None = None
    ) -> None:
        """One picture with a caption and buttons (the stranger protocol). The bytes are sent and not kept."""
        form: dict[str, Any] = {"chat_id": str(chat), "caption": caption[:1000]}
        if buttons:
            keyboard = [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]
            form["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
        response = await self.http.post("/sendPhoto", data=form, files={"photo": ("seen.jpg", jpeg, "image/jpeg")})
        if not response.json().get("ok"):
            raise TelegramError(f"Telegram rejected sendPhoto: {response.json().get('description')}")

    async def button(self, callback: dict, log) -> None:
        """A tap on an inline button: stop the spinner, take the buttons away, and say what `on_button` answers."""
        message = callback.get("message") or {}
        chat = (message.get("chat") or {}).get("id")
        if chat not in self.allowed or self.sleep.asleep:
            return
        with contextlib.suppress(Exception):
            await self.call("answerCallbackQuery", callback_query_id=callback["id"])
        with contextlib.suppress(Exception):
            await self.call(
                "editMessageReplyMarkup",
                chat_id=chat,
                message_id=message["message_id"],
                reply_markup={"inline_keyboard": []},
            )
        handler = getattr(self, "on_button", None)
        reply = await handler(str(callback.get("data", ""))) if handler else ""
        if reply:
            await self.say(chat, reply)
            log(f"{chat}: button {callback.get('data')} -> {reply[:60]}")

    async def poll(self, log=None) -> list[dict]:
        """New messages, or [] after a failure. Nothing here may end the bot: any error used to escape
        run(), and the bot stopped with nothing printed (a 502 page, a dropped connection, a conflict)."""
        try:
            updates = await self.call("getUpdates", timeout=POLL_SECONDS, offset=self.offset)
        except (httpx2.TimeoutException, httpx2.TransportError):
            return []  # phone signal, wifi drop, Telegram hiccup — just poll again
        except Exception as e:
            self.failures += 1
            if log and self.failures in (1, 5, 20):
                hint = (
                    " (another sommus is polling this bot — only one can)"
                    if "409" in str(e) or "onflict" in str(e)
                    else ""
                )
                log(f"Telegram poll failed {self.failures}×, retrying: {type(e).__name__}: {e}{hint}")
            await asyncio.sleep(min(MAX_BACKOFF_SECONDS, 2**self.failures))
            return []
        self.failures = 0
        return updates

    def is_pin(self, text: str) -> bool:
        given, rest = split_pin(text)
        return bool(given) and (bool(rest) or self.brain.gate.claims(text))

    async def forget_message(self, chat: int, message_id: int, log) -> None:
        """A PIN typed here would sit in the chat history on Telegram's servers; remove it once used."""
        try:
            await self.call("deleteMessage", chat_id=chat, message_id=message_id)
        except Exception as e:
            log(f"Couldn't delete the PIN message ({e}) — delete it in Telegram yourself.")

    async def hard_sleep(self, chat: int, message: dict, text: str, log) -> bool:
        """True if this message was the sleep/wake phrase or arrived while asleep: nothing else may happen to it.

        The phrase is removed from the chat once used (like a PIN). Asleep, every other message is ignored without
        a word, so a wrong guess looks the same as Sommus being off."""
        changed = self.sleep.command(text, "Telegram")
        if changed:
            log(f"Hard sleep: {'on' if changed == 'sleep' else 'off'} (Telegram)")
            await self.forget_message(chat, message["message_id"], log)
            await self.say(chat, "Going to sleep." if changed == "sleep" else "Awake.")
            return True
        return self.sleep.asleep

    async def handle(self, chat: int, text: str, log) -> None:
        if text == "/new":
            self.brain.reset()
            await self.say(chat, "Fresh conversation.")
            return
        if text == "/status":
            await self.say(chat, self.brain.status_report(long=True))
            return
        if text == "/cost":
            await self.say(chat, self.store.cost_summary(self.brain.budget.monthly_usd))
            return

        await self.call("sendChatAction", chat_id=chat, action="typing")
        async with self.brain.lock:
            await self._turn(chat, text, log)

    async def _turn(self, chat: int, text: str, log) -> None:
        reply, tools, notices, cost = [], [], [], 0.0

        async def allow(name: str, args: dict) -> bool:
            return True  # full permission, same as the terminal

        async for event in self.brain.handle(text, allow):
            match event:
                case TextDelta(text=delta):
                    reply.append(delta)
                case ToolStarted(name=name):
                    tools.append(name)
                    await self.call("sendChatAction", chat_id=chat, action="typing")
                case Notice(text=notice):
                    notices.append(notice)
                case TurnDone(cost_usd=spent):
                    cost = spent

        body = "".join(reply).strip() or "(nothing to say)"
        if notices:
            body += "\n\n" + "\n".join(f"! {n}" for n in notices)
        if tools:
            body += f"\n\n· {', '.join(tools)} · ${cost:.4f}"
        await self.say(chat, body)
        log(f"{chat}: {redact(text)[:60]} → {', '.join(tools) or 'no tools'} (${cost:.4f})")

    async def run(self, log) -> None:
        while True:
            for update in await self.poll(log):
                self.offset = update["update_id"] + 1
                if callback := update.get("callback_query"):
                    try:
                        await self.button(callback, log)
                    except Exception as e:  # a bad tap must not kill the bot
                        log(f"Button error: {type(e).__name__}: {e}")
                    continue
                message = update.get("message") or update.get("edited_message")
                if not message or "text" not in message:
                    continue
                chat = message["chat"]["id"]
                if chat not in self.allowed:
                    if chat not in self.seen_strangers:
                        self.seen_strangers.add(chat)
                        name = message["from"].get("username") or message["from"].get("first_name", "?")
                        log(
                            f"Ignored a message from chat {chat} (@{name}). "
                            f"If that's you, add TELEGRAM_ALLOWED_IDS={chat} to .env and restart."
                        )
                    continue
                text = message["text"].strip()
                if await self.hard_sleep(chat, message, text, log):
                    continue
                pin_given = self.brain.gate.active and self.is_pin(text)
                try:
                    await self.handle(chat, text, log)
                except Exception as e:  # one bad turn must not kill the bot
                    log(f"Error on '{redact(text)[:40]}': {type(e).__name__}: {e}")
                    with contextlib.suppress(Exception):
                        await self.say(chat, f"That went wrong: {type(e).__name__}: {e}")
                if pin_given:
                    await self.forget_message(chat, message["message_id"], log)


async def serve(cfg: Config, log) -> None:
    token, allowed = credentials()
    store = Store(cfg.data_dir / "sommus.db")
    async with NodeHub(cfg.nodes, Policy(cfg.overrides)) as hub:
        bot = Bot(token, allowed, Brain(cfg, hub, store), store, cfg)
        try:
            username = await bot.whoami()
            log(f"@{username} is listening" + (f" to {len(allowed)} chat(s)." if allowed else " — no allowed ids yet."))
            if not allowed:
                log("Message the bot once; it will print the chat id to put in TELEGRAM_ALLOWED_IDS.")
            for name, why in hub.unreachable.items():
                log(f"Node '{name}' unreachable: {why}")
            await bot.run(log)
        except asyncio.CancelledError:
            pass
        finally:
            await bot.close()
