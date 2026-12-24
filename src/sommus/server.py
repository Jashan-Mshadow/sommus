"""`sommus serve`: the always-on brain, on the Oracle free server.

One process holds the brain and everything that should work with the laptop closed: Telegram, Gmail, web
search, the vault (a clone of its private repo, synced by git), the morning brief and the nudges, and /ask for
the iPhone's Action Button. The Mac's tools arrive over the tailnet from `sommus node` (remote.py); while the
Mac sleeps they answer "the laptop is asleep" instead of vanishing, and a few small ones ([mac_queue]) wait
here and run when it wakes (brain/later.py).

/ask listens only on the server's tailnet address, and every caller is checked with `tailscale whois`: it must
be one of Jashan's own devices. So the phone needs no token, and nothing on the public internet can reach it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sommus import (
    activity,
    brief,
    config,
    devices,
    initiative,
    night,
    phone_more,
    scenes,
    sleepmode,
    status,
    stranger,
    supplements,
    wakeup,
)
from sommus.brain import campus, diary, fastpath
from sommus.brain.later import Later
from sommus.brain.loop import Answer, Brain, Notice, ToolFinished, ToolStarted
from sommus.brain.nodes import NodeHub, plain_error
from sommus.brain.permissions import Policy
from sommus.brain.store import Store
from sommus.contacts import ContactBook
from sommus.herald import Herald
from sommus.reminders import Reminders

VAULT_SYNC_SECONDS = 300
TICK_SECONDS = 30
# Lines said first that he might answer: the brain is told about these (initiative.note_for), not about status pings.
ANSWERABLE = {
    "morning brief", "greeting", "class nudge", "due tomorrow", "supplements", "reminder", "check-in",
}  # fmt: skip
ACTIVITY_EVERY_SECONDS = 600  # today's activity note in the vault; the vault sync pushes it
CONTACTS_EVERY_SECONDS = 6 * 3600  # recopy the Mac's contacts this often, when it's awake
GREET_RETRY_SECONDS = 600  # the Mac was awake but didn't say good morning (muted): try again this much later
MAX_PHONE_ACTIONS = 8  # one /ask; a runaway turn can't hand the Shortcut a hundred things to do


# ---------------------------------------------------------------- the phone's own tools


class Phone:
    """Tools that run on the iPhone itself. The brain can't reach into a phone, so a tool here only queues the
    action; /ask hands it back and the Shortcut does it (flashlight, a text from the phone, an alarm)."""

    def __init__(self, zone: ZoneInfo | None = None, clock=None, state: Path | None = None) -> None:
        self.present = False  # true only while a request from the iPhone is being handled
        self.action: dict[str, Any] = {}  # the first action: what a Shortcut from before `actions` runs
        self.actions: list[dict[str, Any]] = []  # every action queued for this request (phone_more.py)
        self.many = False  # this request's Shortcut sent "v": 2, so it loops over `actions`
        self.telegram: Callable[[str], Awaitable[None]] | None = None  # set by Server: sends to his Telegram chat
        self.zone = zone or ZoneInfo("America/Toronto")
        self.clock = clock or (lambda: datetime.now(self.zone))
        # When an alarm was last handed to the Shortcut, and when the Shortcut last said it made one (/phone/done).
        # The server can't see the phone: a handed-out alarm only counts once the phone has confirmed the last one.
        self.state_path = state
        self.alarms: dict[str, str] = {}
        if state:
            with contextlib.suppress(OSError, ValueError):
                self.alarms = dict(json.loads(state.read_text()))

    def _note(self, key: str) -> None:
        self.alarms[key] = self.clock().isoformat(timespec="seconds")
        if self.state_path:
            with contextlib.suppress(OSError):
                self.state_path.write_text(json.dumps(self.alarms))

    def alarms_work(self) -> bool:
        """True when the Shortcut has confirmed the last alarm it was handed (so its alarm step exists)."""
        done = self.alarms.get("confirmed", "")
        return bool(done) and done >= self.alarms.get("sent", "")

    def confirmed(self, action: str) -> None:
        """The Shortcut's alarm branch called /phone/done after Create Alarm."""
        if action == "alarm":
            self._note("confirmed")

    def _hand_alarm(self, when: datetime, label: str) -> bool:
        """Queue an alarm for the Shortcut; False if the phone already has an action this request."""
        if self.action:
            return False
        self.action = {
            "action": "alarm",
            "time": f"{when:%H:%M}",  # what the Shortcut's Create Alarm reads
            "at": when.isoformat(timespec="minutes"),
            "label": label.strip() or "Sommus",
        }
        # Also in the list the Version 2 Shortcut loops over: only `action` held it, so the loop never saw an alarm.
        self.actions.append(self.action)
        self._note("sent")
        return True

    def backup_alarm(self, at: datetime) -> str:
        """For a wake-up set from the iPhone: also put an alarm in its Clock, but only when the Shortcut has shown
        it can make one. Returns what to tell him, or ''."""
        if not self.present or not self.alarms_work():
            return ""
        when = at.replace(tzinfo=self.zone) if at.tzinfo is None else at
        if not self._hand_alarm(when, "Wake up"):
            return ""
        return f"Your phone's Clock gets an alarm for {spoken_time(when, self.clock())} too."

    def node(self):
        from mcp.server.mcpserver import MCPServer
        from mcp.types import ToolAnnotations

        server = MCPServer("phone", log_level="WARNING")
        quick = ToolAnnotations(read_only_hint=False, destructive_hint=False)

        away = (
            "Not done: this only works while Jashan is talking through his iPhone (the Action Button). Tell him it "
            "didn't happen, and that it works when he asks through the Action Button."
        )

        def queue(action: dict[str, Any], done: str) -> str:
            if not self.present:
                return away
            if self.action and not self.many:
                return f"Not done: the phone can do one thing per request; already queued: {self.action['action']}."
            if len(self.actions) >= MAX_PHONE_ACTIONS:
                return f"Not done: {MAX_PHONE_ACTIONS} phone actions is the most for one request."
            self.action = self.action or action
            self.actions.append(action)
            return done

        @server.tool(annotations=quick, structured_output=False)
        def phone_flashlight(on: bool = True) -> str:
            """Turn the iPhone's flashlight on or off. Only when the request came from the iPhone."""
            action = "flashlight_on" if on else "flashlight_off"
            return queue({"action": action}, "Flashlight " + ("on." if on else "off."))

        @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True), structured_output=False)
        def phone_text(to: str, message: str) -> str:
            """Send an iMessage/SMS from the iPhone. Only when the request came from the iPhone.

            Args:
                to: A phone number (look a name up with find_contact first) or an email for iMessage.
                message: The text to send, as Jashan would write it.
            """
            return queue({"action": "text", "to": to, "message": message}, f"Texting {to} from the phone.")

        @server.tool(annotations=quick, structured_output=False)
        def phone_alarm(time_24h: str, day: str = "", label: str = "") -> str:
            """Set an alarm in the iPhone's Clock app. Only when the request came from the iPhone. An iPhone
            alarm rings at the next time of day it's set for, so it's for the next 24 hours; anything later
            is a reminder (set_reminder). From Telegram or the Mac use schedule_wakeup instead. Never tell him
            the alarm is set unless this tool's reply says it is.

            Args:
                time_24h: The time it rings, "13:05" (also accepts "1:05 PM").
                day: "2026-10-08" when he named a day; leave empty for the next time it's that time.
                label: Optional alarm name.
            """
            if not self.present:
                # From Telegram or the Mac the phone can't be reached at all (it only acts inside an Action
                # Button request), so nothing here may sound like an alarm was set.
                return (
                    "No phone alarm was set: the iPhone only does things while he talks through its Action Button, "
                    "so alarms can't be put on it from here. Say that plainly, and offer schedule_wakeup (said out "
                    "loud on the Mac at the time, and sent to Telegram) or set_reminder (a Telegram ping) instead."
                )
            try:
                when = alarm_time(time_24h, day, self.clock())
            except ValueError as e:
                return str(e)
            works = self.alarms_work()  # before this one counts as sent
            if not self._hand_alarm(when, label):
                return f"The phone can do one thing per request; already queued: {self.action['action']}."
            said = spoken_time(when, self.clock())
            if works:
                return f"Setting an alarm on your phone for {said}."
            # 2026-11-26: "set" was said, the Shortcut got the alarm, Clock showed nothing. Until the phone confirms
            # one (docs/IPHONE.md, step 7), say only what is known.
            return (
                f"Sent a {said} alarm to the phone's Shortcut, but it has never confirmed making one, so it may "
                "not ring. Tell him exactly that: check Clock, Alarms; if it isn't there the Shortcut needs its "
                "alarm step (docs/IPHONE.md). Do not say the alarm is set. Offer schedule_wakeup as a backup."
            )

        @server.tool(annotations=quick, structured_output=False)
        def phone_music(what: str = "", control: str = "play") -> str:
            """Play music on the iPhone through Apple Music, or pause/skip. Only when the request came from the
            iPhone.

            Args:
                what: A playlist, album, song or artist name to play ("Lofi Study"); empty to just resume.
                control: "play" (default, with `what` to pick something), "pause", "next" or "previous".
            """
            control = control.strip().lower()
            if control not in {"play", "pause", "next", "previous"}:
                return "control must be play, pause, next or previous."
            return queue(
                {"action": "music", "control": control, "what": what.strip()},
                f"Playing {what.strip()} on the phone." if control == "play" and what.strip() else f"Music: {control}.",
            )

        @server.tool(annotations=quick, structured_output=False)
        def phone_focus(mode: str, on: bool = True) -> str:
            """Turn an iPhone Focus on or off (Do Not Disturb, Sleep, Study, Work...). Only when the request came
            from the iPhone.

            Args:
                mode: The Focus's name as it appears in Settings, e.g. "Do Not Disturb", "Sleep", "Study".
                on: True to turn it on (default), False to turn it off.
            """
            if not mode.strip():
                return "Which Focus?"
            return queue(
                {"action": "focus_on" if on else "focus_off", "mode": mode.strip()},
                f"{mode.strip()} Focus {'on' if on else 'off'}.",
            )

        @server.tool(annotations=quick, structured_output=False)
        async def send_telegram_message(text: str) -> str:
            """Send a message to Jashan's own Telegram chat, so long text (a routine, a list, a summary) lands
            on his phone. Use this instead of a reminder with no time.

            Args:
                text: The message, written as it should read on the phone. Long text is split automatically.
            """
            if self.telegram is None:
                return "Telegram isn't connected on this brain."
            if not text.strip():
                return "Nothing to send."
            await self.telegram(text)
            return "Sent to his Telegram."

        phone_more.register(server, queue, quick)  # open, timer, volume, brightness, directions, a Shortcut
        return server


ALARM_TIME = re.compile(r"^(\d{1,2})(?:[:.h]?(\d{2}))?\s*(?:([ap])\.?\s*m?\.?)?$", re.I)


def alarm_time(said: str, day: str, now: datetime) -> datetime:
    """When an alarm said as "13:05", "1:05 PM", "7am" or "0730" rings: on `day` ("2026-10-08") if one was
    given, else the next time the clock shows it. `now` is aware, in Jashan's zone. Raises ValueError with a
    message for the model when the time can't be read, is past, or is beyond what an iPhone alarm can do."""
    found = ALARM_TIME.match(said.strip())
    if not found:
        raise ValueError(f"Couldn't read the alarm time '{said}'. Use 24-hour time, like 13:05.")
    hour, minute, half = int(found[1]), int(found[2] or 0), (found[3] or "").lower()
    if half:
        if not 1 <= hour <= 12:
            raise ValueError(f"'{said}' isn't a time.")
        hour = hour % 12 + (12 if half == "p" else 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"'{said}' isn't a time.")
    if day.strip():
        try:
            date = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        except ValueError:
            raise ValueError(f"Couldn't read the day '{day}'. Use 2026-10-08.") from None
        when = datetime.combine(date, datetime.min.time().replace(hour=hour, minute=minute), now.tzinfo)
        if when <= now:
            raise ValueError(f"{when:%A %B %-d, %-I:%M %p} has already passed.")
        if when - now > timedelta(hours=24):
            raise ValueError(
                f"An iPhone alarm can't be set for {when:%A %B %-d} yet: it rings the next time the clock shows "
                f"{when:%-I:%M %p}. Use set_reminder for {when:%Y-%m-%d %H:%M} instead, and say so."
            )
        return when
    when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return when if when > now else when + timedelta(days=1)


def shortcut_version(body: dict) -> int:
    """The `v` the Shortcut sent: 2 means it loops over `actions`; missing (every Shortcut before it) is 1."""
    try:
        return int(float(str(body.get("v", 1)).strip() or 1))
    except ValueError:
        return 1


def spoken_time(when: datetime, now: datetime) -> str:
    """'1:05 PM', '7:30 AM tomorrow'."""
    said = f"{when:%-I:%M %p}"
    return said if when.date() == now.date() else f"{said} tomorrow"


# ---------------------------------------------------------------- who's asking


class Tailnet:
    """Is this address one of Jashan's devices? Asked of tailscaled, cached for ten minutes."""

    def __init__(self) -> None:
        self._owner: str | None = None
        self._seen: dict[str, tuple[bool, float]] = {}

    def _run(self, *args: str) -> dict:
        # --json before the address: Go's flag parsing stops at the first plain argument.
        done = subprocess.run(["tailscale", args[0], "--json", *args[1:]], capture_output=True, text=True, timeout=5)
        return json.loads(done.stdout) if done.returncode == 0 else {}

    def owner(self) -> str:
        """The tailnet user this server belongs to: Jashan."""
        if not self._owner:
            self._owner = str(self._run("status").get("Self", {}).get("UserID", ""))
        return self._owner

    def is_mine(self, address: str) -> bool:
        seen = self._seen.get(address)
        if seen and time.monotonic() - seen[1] < 600:
            return seen[0]
        try:
            who = str(self._run("whois", address).get("Node", {}).get("User", ""))
            mine = bool(who) and who == self.owner()
        except Exception:
            mine = False
        self._seen[address] = (mine, time.monotonic())
        return mine


# ---------------------------------------------------------------- the server


class Server:
    def __init__(
        self,
        cfg: config.Config,
        hub: NodeHub,
        store: Store,
        phone: Phone,
        log=print,
        reminders: Reminders | None = None,
        contacts: ContactBook | None = None,
        calendar=None,
        wakeups: wakeup.WakeUps | None = None,
        scene_book: scenes.Scenes | None = None,
    ):
        self.cfg, self.hub, self.store, self.phone, self.log = cfg, hub, store, phone, log
        phone.telegram = self.tell
        self.reminders, self.contacts, self.calendar = reminders, contacts, calendar
        # One Sommus: Telegram (written replies), the iPhone (spoken) and the Mac's live mode (relayed through
        # Gemini) each get the system prompt that fits, but share one conversation, one PIN lock and one lock
        # on turns. Ask on the phone, follow up on the laptop.
        self.brain = Brain(cfg, hub, store)
        self.voice_brain = Brain(cfg, hub, store, voice=True)
        self.voice_brain.channel = "iPhone (Action Button); the reply is spoken"
        self.relay_brain = Brain(cfg, hub, store, relay=True)
        self.relay_brain.channel = "MacBook (live voice)"
        for other in (self.voice_brain, self.relay_brain):
            other.said_first = self.brain.said_first  # what was said first is known wherever he answers it
        self.brain.source, self.voice_brain.source, self.relay_brain.source = "Telegram", "iPhone", "Mac live"
        for other in (self.voice_brain, self.relay_brain):
            other.messages, other.gate, other.lock = self.brain.messages, self.brain.gate, self.brain.lock
        # Music, timers, opening an app: on the device he's talking from, else whichever is there (devices.py).
        for brain, here in ((self.brain, ""), (self.voice_brain, "phone"), (self.relay_brain, "mac")):
            brain.route = lambda quick, here=here: devices.route(quick, here, self.device_available)
        self.scenes = scene_book or scenes.Scenes()
        self._wire_scenes()
        self.bot = None
        self.sleep = sleepmode.Sleep(cfg.data_dir)  # hard sleep: see sleepmode.py
        self.tailnet = Tailnet()
        self.state_path = cfg.data_dir / "brief_state.json"
        self.state = self._load_state()
        # Nudges speak on the Mac when it's awake and it isn't quiet hours; otherwise Telegram, as before.
        self.said_path = cfg.data_dir / "said.jsonl"
        self.herald = Herald(hub, self.tell, config.section("brief"), log, busy=self.busy, record=self.record_said)
        self.phrases = brief.Phrasebook()
        own_words = config.section("initiative")
        self.writer = initiative.Writer(  # puts nudges in its own words; the templates are the fallback
            lambda: self.brain.client, store, cfg.name, cfg.user, own_words.get("model", initiative.MODEL),
            bool(own_words.get("own_words", True)), self._affordable, log,
        )  # fmt: skip
        self.say_as = config.section("voice").get("say_as", {})
        self._greet_tried = -GREET_RETRY_SECONDS
        self._activity_at = -ACTIVITY_EVERY_SECONDS
        self.wakeups = wakeups  # "wake me up at 7:50": rung from fire_reminders, stopped by any message (wakeup.py)
        if wakeups:
            wakeups.attach(self.tell, self.busy, lambda: self.herald.private_audio(), self.record_said, log)
            for brain in (self.brain, self.voice_brain, self.relay_brain):
                brain.wakeups = wakeups

    # -- several devices at once (scenes.py, devices.py)

    def device_of(self, tool: str) -> str:
        owner = next((t.node for t in self.hub.tools if t.tool.name == tool), None)
        return devices.device_of(owner, (n.name for n in self.cfg.nodes if n.where == "mac"))

    def device_available(self, device: str) -> bool:
        if device == "phone":
            return self.phone.present  # the Shortcut is waiting for this request's answer
        if device == "mac":
            return all(self.hub.reachable(n.name) for n in self.cfg.nodes if n.where == "mac")
        return True

    def _wire_scenes(self) -> None:
        async def decline(name: str, args: dict) -> bool:
            return False  # a scene never stops halfway to ask: that step is skipped and named

        async def step(tool: str, args: dict) -> Any:
            # The brain whose turn is running the scene (Telegram, the iPhone or live mode), so the step is judged
            # against the request he actually made.
            brain = getattr(self.hub, "caller", None) or self.brain
            return await brain._run_tool(self.store.last_turn_id(), tool, args, decline)

        book = self.scenes
        book.call = step
        book.available = self.device_available
        book.device_of = self.device_of
        book.has_tool = lambda tool: self.hub.tier(tool) is not None
        book.needs_pin = self.brain.gate.needs_pin
        book.here = lambda: (
            "phone" if self.phone.present else "mac" if getattr(self.hub, "caller", None) is self.relay_brain else ""
        )

    def record_said(self, kind: str, text: str, route: str) -> None:
        activity.record_said(self.said_path, kind, text, route)
        if kind in ANSWERABLE and route.startswith(("spoken", "telegram")):
            self.brain.said_first.append((datetime.now(), text[:300]))
            del self.brain.said_first[:-10]

    def _affordable(self) -> bool:
        budget = self.brain.budget
        return self.store.cost_month() < budget.monthly_usd * budget.cheap_at

    def write_activity(self, now: datetime) -> None:
        """Rewrite today's (and, just after midnight, yesterday's) activity note in the vault."""
        vault = Path(os.environ.get("SOMMUS_VAULT_PATH", "~/Documents/Jashans_Brain")).expanduser()
        if not vault.is_dir():
            return
        days = {now.date().isoformat()}
        if now.hour == 0:
            days.add((now - timedelta(days=1)).date().isoformat())
        for day in sorted(days):
            turns, said = self.store.day_turns(day), activity.said_on(self.said_path, day)
            if turns or said:
                activity.write_day(vault, day, turns, said)

    def _load_state(self) -> dict:
        with contextlib.suppress(OSError, ValueError):
            return json.loads(self.state_path.read_text())
        return {}

    def _save_state(self) -> None:
        with contextlib.suppress(OSError):
            self.state_path.write_text(json.dumps(self.state))

    # -- the iPhone

    async def ask(self, text: str, many: bool = False) -> dict[str, Any]:
        """`many`: the Shortcut sent "v": 2 and runs every entry of `actions`; an older one runs only `action`."""
        reply = Answer()
        notices: list[str] = []

        async def allow(name: str, args: dict) -> bool:
            return True

        async with self.brain.lock:
            self.phone.present, self.phone.action, self.phone.actions, self.phone.many = True, {}, [], many
            try:
                async for event in self.voice_brain.handle(text, allow):
                    reply.add(event)
                    if isinstance(event, Notice):
                        notices.append(event.text)
            finally:
                self.phone.present, self.phone.many = False, False
        said = reply.text or "Done."
        actions = [dict(a) for a in self.phone.actions]
        from sommus.phone_more import tagged

        actions = [tagged(a) for a in actions]  # is_<kind> flags: what the generated Shortcut's Ifs check
        return {"reply": said, **({"action": ""} | self.phone.action), "actions": actions, "notices": notices}

    def app(self):
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        async def ask(request: Request) -> JSONResponse:
            caller = request.client.host if request.client else ""
            if not await asyncio.to_thread(self.tailnet.is_mine, caller):
                self.log(f"Refused /ask from {caller}: not one of Jashan's devices")
                return JSONResponse({"reply": "Not allowed."}, status_code=403)
            raw = await request.body()
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw.decode(errors="replace")
            many = False
            if isinstance(body, dict):
                many = shortcut_version(body) >= 2
                # The Shortcut's JSON key is easy to leave blank or misspell: take "text", else any string in it.
                text = str(body.get("text") or next((v for v in body.values() if isinstance(v, str) and v.strip()), ""))
            else:
                text = str(body)
            text = text.strip()
            changed = self.sleep.command(text, "iPhone")
            if changed == "sleep":
                self.log("Hard sleep: on (iPhone)")
                return JSONResponse({"reply": "Going to sleep.", "action": "sleep"})
            if changed == "wake":
                self.log("Hard sleep: off (iPhone)")
                return JSONResponse({"reply": "Awake.", "action": ""})
            if self.sleep.asleep:  # silent: the Shortcut just stops listening
                return JSONResponse({"reply": "", "action": "sleep"})
            if not text:
                self.log(f"/ask got no words: {len(raw)} bytes, {raw[:120]!r}")
                # Silence in the Shortcut's loop means he's done: end it rather than ask again and again.
                return JSONResponse({"reply": "Going to sleep.", "action": "sleep"})
            ringing = self.wakeups is not None and self.wakeups.ringing()  # then "okay" means "I'm up"
            # "you're good to go": the Shortcut stops listening. Unless an alarm is ringing, or it names a scene
            # ("goodnight" is one).
            if fastpath.DISMISS.match(text) and not ringing and not scenes.find(text, self.scenes.read()):
                return JSONResponse({"reply": "Going to sleep.", "action": "sleep"})

            try:
                result = await self.ask(text, many=many)
            except Exception as e:
                self.log(f"/ask failed: {type(e).__name__}: {e}")
                result = {"reply": "Something went wrong on my end.", "action": ""}
            done = ", ".join(a.get("action", "") for a in result.get("actions", [])) or result.get("action") or "reply"
            self.log(f"iPhone: {text[:50]!r} → {done}")
            return JSONResponse(result)

        async def phone_done(body: dict) -> dict[str, Any]:
            """The Shortcut, right after Create Alarm: proof its alarm step exists (Phone.alarms_work)."""
            self.phone.confirmed(str(body.get("action", "")))
            self.log(f"iPhone confirmed: {body.get('action', '?')}")
            return {"ok": True}

        async def health(_request: Request) -> JSONResponse:
            mac = all(self.hub.reachable(n.name) for n in self.cfg.nodes if n.where == "mac")
            return JSONResponse({"ok": True, "mac": mac, "asleep": self.sleep.asleep})

        def mine(handler):
            async def checked(request: Request) -> JSONResponse:
                caller = request.client.host if request.client else ""
                if not await asyncio.to_thread(self.tailnet.is_mine, caller):
                    self.log(f"Refused {request.url.path} from {caller}")
                    return JSONResponse({"error": "not allowed"}, status_code=403)
                # /live/tools only lists names (the Mac needs it to start up while the server sleeps)
                if self.sleep.asleep and request.url.path not in ("/live/sleep", "/live/tools"):
                    return JSONResponse({"error": "asleep", "asleep": True}, status_code=423)
                try:
                    body = await request.json() if request.method == "POST" else {}
                except ValueError:
                    return JSONResponse({"error": "the body isn't JSON"}, status_code=400)
                try:
                    return JSONResponse(await handler(body if isinstance(body, dict) else {}))
                except Exception as e:
                    self.log(f"{request.url.path} failed: {type(e).__name__}: {e}")
                    return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)

            return checked

        routes = [
            Route("/ask", ask, methods=["POST"]),
            Route("/health", health),
            Route("/live/tools", mine(self.live_tools)),
            Route("/live/ask", mine(self.live_ask), methods=["POST"]),
            Route("/live/tool", mine(self.live_tool), methods=["POST"]),
            Route("/live/pin", mine(self.live_pin), methods=["POST"]),
            Route("/live/gate", mine(self.live_gate), methods=["POST"]),
            Route("/live/sleep", mine(self.live_sleep), methods=["POST"]),
            Route("/phone/done", mine(phone_done), methods=["POST"]),
        ]
        return Starlette(routes=routes)

    # -- the Mac's live mode, as a client of this brain (client.py)

    def gate_state(self) -> dict[str, Any]:
        gate = self.brain.gate
        left = max(0.0, gate.unlocked_until - gate.clock()) if gate.unlocked else 0.0
        return {"pending": gate.pending, "unlocked_for": left, "expecting": gate.expecting}

    async def live_tools(self, _body: dict) -> dict[str, Any]:
        return {"tools": self.hub.api_tools()}

    async def live_ask(self, body: dict) -> dict[str, Any]:
        answer, notices = Answer(), ""
        tools: list[dict[str, Any]] = []  # what ran, for the app's activity feed

        async def allow(name: str, args: dict) -> bool:
            return True

        async with self.brain.lock:
            async for event in self.relay_brain.handle(str(body.get("text", "")), allow):
                answer.add(event)
                if isinstance(event, Notice):
                    notices += f" ({event.text})"
                elif isinstance(event, ToolStarted):
                    tools.append({"name": event.name, "input": event.input})
                elif isinstance(event, ToolFinished) and tools:
                    tools[-1].update(ok=not event.is_error, output=event.output[:200])
        return {"reply": (answer.text + notices).strip(), "tools": tools, **self.gate_state()}

    async def live_tool(self, body: dict) -> dict[str, Any]:
        result = await self.relay_brain.call_tool(str(body["name"]), dict(body.get("args") or {}), str(body["asked"]))
        return {"text": result.text, "decision": result.decision, "is_error": result.is_error, **self.gate_state()}

    async def live_pin(self, body: dict) -> dict[str, Any]:
        """A PIN heard or typed on the Mac (never sent to Google): checked here, where the lock is."""
        gate = self.brain.gate
        answer = gate.attempt(str(body.get("text", "")))
        if gate.unlocked:
            for brain in (self.brain, self.voice_brain, self.relay_brain):
                brain.note_unlocked()
        return {"answer": answer, **self.gate_state()}

    async def live_sleep(self, body: dict[str, Any]) -> dict[str, Any]:
        """The Mac's typed line: it is the sleep or wake phrase, or nothing. Works while asleep (it is how to wake)."""
        changed = self.sleep.command(str(body.get("text", "")), "Mac")
        if changed:
            self.log(f"Hard sleep: {'on' if changed == 'sleep' else 'off'} (Mac)")
            if changed == "wake" and night.now_quiet():  # the Mac makes no sound at night: confirm here, silently
                await self.tell("Awake. (It's night, so I said nothing out loud.)")
        return {"changed": changed, "asleep": self.sleep.asleep}

    async def live_gate(self, body: dict) -> dict[str, Any]:
        gate = self.brain.gate
        match body.get("do"):
            case "clear_pending":
                gate.pending = None
            case "lock":
                gate.lock()
            case "vouch":
                gate.vouch()
            case "unvouch":
                gate.unvouch()
            case "new":
                self.brain.reset()
        return self.gate_state()

    # -- what Sommus says first

    async def tell(self, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None:
        if not self.bot or self.sleep.asleep:
            return
        silent = night.now_quiet()  # at night his phone doesn't buzz either: it waits on the lock screen
        for chat in self.bot.allowed:
            with contextlib.suppress(Exception):
                if silent:
                    await self.bot.say(chat, text, buttons, silent=True)
                else:
                    await (self.bot.say(chat, text, buttons) if buttons else self.bot.say(chat, text))

    async def button_pressed(self, data: str) -> str:
        """A tap on a Telegram button under a nudge. "Took them" logs what the last supplement nudge listed."""
        if data == "wake:up":
            stopped = await self.wakeups.stop("the Telegram button") if self.wakeups else ""
            return stopped or "That alarm is already off."
        if (who := stranger.parse_button(data)) is not None:
            # The stranger protocol runs on the Mac with the camera; the answer goes back there (stranger.py).
            if self.hub.tier("stranger_answer") is None:
                return "The camera side isn't running, so there's nobody to let in."
            result = await self.hub.call("stranger_answer", {"visit_id": who[0], "answer": who[1]})
            return result.text
        pending = self.state.get("supp_pending") or {}
        if data == "supp:skip":
            self.state["supp_pending"] = {}
            self._save_state()
            return "Okay, skipped."
        if data == "supp:took":
            items = pending.get("items") or []
            if not items:
                return "Nothing is waiting to be logged."
            result = await self.hub.call(
                "log_supplements", {"items": ", ".join(items), "scheduled": ", ".join(pending.get("scheduled") or [])}
            )
            self.state["supp_pending"] = {}
            self._save_state()
            return result.text if not result.is_error else "I couldn't log that. Tell me which ones you took."
        return ""

    async def _mail(self) -> str:
        with contextlib.suppress(Exception):
            query = {"query": "is:unread category:primary newer_than:1d", "limit": 10}
            found = await self.hub.call("search_email", query)
            if not found.is_error:
                return brief.unread_summary(found.text)
        return ""

    def _weather(self) -> str:
        with contextlib.suppress(Exception):
            return self.brain._weather(["weather", "today"], None)  # home, from [fastpath], as the brain reads it
        return ""

    async def _calendar_today(self, now: datetime) -> list:
        """Today's calendar events, classes left out (the schedule file already covers those)."""
        if not self.calendar:
            return []
        from sommus import calendars

        with contextlib.suppress(Exception):
            found = await asyncio.to_thread(self.calendar.events, now.date(), 1)
            return [e for e in found if not calendars.CLASS_EVENT.match(e.title)]
        return []

    async def busy(self, now: datetime) -> str:
        """What he's in the middle of (a class, a calendar event), or ''. Nudges aren't said out loud then."""
        with contextlib.suppress(Exception):
            schedule = campus.cached(campus.schedule_path())
            local = now.astimezone(schedule.zone) if now.tzinfo else now.replace(tzinfo=schedule.zone)
            for session in schedule.on(local.date()):
                end = session.end or session.start + timedelta(minutes=50)
                if session.start <= local < end:
                    return session.label
        for event in await self._calendar_today(now if now.tzinfo else now.astimezone()):
            if not event.all_day and event.start <= (now if now.tzinfo else now.astimezone()) < (
                event.end or event.start + timedelta(hours=1)
            ):
                return event.title
        return ""

    async def morning_brief(self, now: datetime) -> str:
        schedule = campus.cached(campus.schedule_path())
        weather = await asyncio.to_thread(self._weather)
        ranked, _added = campus.task_sections(campus.todo_path())
        gym = brief.gym_today(config.section("gym"), now.date())
        events = [
            f"{e.title} (all day)" if e.all_day else f"{campus.clock(e.start)} {e.title}"
            for e in await self._calendar_today(now)
        ]
        quip = brief.morning_quip(gym, len(schedule.due_within(now, 3)), self.phrases)
        # The details stay a list from plain code. The first line is Sommus's own: what matters about today. The mail
        # isn't among its facts: subject lines are other people's words.
        plain = brief.morning(schedule, now, weather, "", ranked, gym, events)
        start = f"Morning. {now:%A, %B %-d}."
        opener = await self.writer.write(
            initiative.Moment(
                "good morning message, the opening of a brief: the details are listed right under it, so don't repeat "
                "them, say what matters about today",
                plain,
                start,
            ),
            now,
        )
        opener = "" if opener == start else opener
        text = brief.morning(schedule, now, weather, await self._mail(), ranked, gym, events, quip, opener)
        if self.reminders and (today := brief.reminders_today(self.reminders.open(), now)):
            text += "\n" + today
        return text

    async def check_mac(self, now: datetime) -> None:
        """Tell him once if the Mac side (live mode, Mac tools, Bluetooth) has been unreachable for a while, and once
        when it is back. It sat off for three days (2026-11-22 to 11-25) without a word."""
        nodes = [n.name for n in self.cfg.nodes if n.where == "mac"]
        if not nodes:
            return
        settings = config.section("status")
        if not settings.get("mac_alert", True):  # the Mac is off on purpose: the server and the phone are all he wants
            return
        up = all(self.hub.reachable(name) for name in nodes)
        event = status.presence.observe(
            up,
            now.replace(tzinfo=None),
            timedelta(minutes=int(settings.get("mac_alert_minutes", 30))),
            (int(settings.get("alert_from_hour", 10)), int(settings.get("alert_until_hour", 23))),
        )
        # Once a day at most: 45 of these and 45 "back online" went out from 2026-11-09 to 12-16, more than any other
        # message, and a closed lid is not news.
        if event == "down" and self.state.get("mac_alert_day") == now.date().isoformat():
            return
        if event == "down":
            self.state.update(mac_alert_day=now.date().isoformat(), mac_told=True)
            self._save_state()
            since = status.presence.since
            text = (
                f"The Mac side of Sommus has been offline since {status._clock(since)}: voice, Mac controls and the "
                "Bluetooth plug are off. Open Sommus.app or check that the Mac is awake and `sommus live` is running."
            )
            await self.tell(text)
            self.record_said("mac offline", text, "telegram")
        elif event == "back" and self.state.pop("mac_told", None):
            self._save_state()
            await self.tell("The Mac side of Sommus is back online.")
            self.record_said("mac back", "The Mac side of Sommus is back online.", "telegram")

    async def tick(self, now: datetime) -> None:
        settings = config.section("brief")
        try:
            schedule = campus.cached(campus.schedule_path())
        except Exception:
            return
        now = now.astimezone(schedule.zone)
        today = now.date().isoformat()
        morning = brief.due_at(settings.get("morning", "07:00"), now.date(), schedule.zone)
        if now >= morning and self.state.get("brief") != today and (now - morning).total_seconds() < 3 * 3600:
            self.state["brief"] = today
            self._save_state()
            text = await self.morning_brief(now)
            await self.tell(text)
            self.record_said("morning brief", text, "telegram")
        await self.greet(schedule, now, morning)
        evening = brief.due_at(settings.get("evening", "20:00"), now.date(), schedule.zone)
        if now >= evening and self.state.get("evening") != today and (now - evening).total_seconds() < 3600:
            self.state["evening"] = today
            self._save_state()
            if heads_up := brief.due_tomorrow(schedule, now):
                spoken = brief.spoken_due_tomorrow(schedule, now, self.say_as, self.phrases)
                spoken = await self.writer.write(initiative.Moment("evening heads-up", spoken, spoken), now)
                await self.herald.deliver(heads_up, spoken, now, kind="due tomorrow")
        sent = {tuple(k) for k in self.state.get("nudged", [])}
        for session in brief.classes_starting(schedule, now, int(settings.get("nudge_minutes", 15)), sent):
            spoken = brief.spoken_class_nudge(session, now, self.say_as, self.phrases)
            await self.herald.deliver(brief.class_nudge(session, now), spoken, now, kind="class nudge")
        # Keep what can still matter (classes from the last day on). Trimming a sorted list to its last 50 used
        # to drop the newest keys whenever their course sorted early (COMMST, ECE 105), so those nudged every tick.
        self.state["nudged"] = brief.recent_nudges(sent, now)
        self._save_state()
        await self.supplement_nudges(now)
        await self.check_in(now)

    async def check_in(self, now: datetime) -> None:
        """Start a conversation when there's a reason to (initiative.py): something due tonight, something from the
        diary worth asking about, a to-do he keeps skipping. Twice a day at most, less when he doesn't answer."""
        if not config.section("initiative").get("check_ins", True):
            return
        clock = now.replace(tzinfo=None)
        state = self.state.setdefault("initiative", {})
        topic = initiative.pick(state, clock, self._topics(now), self.store.last_heard())
        if topic is None or await self.busy(now):
            return
        if topic.rank > 0 and await self.herald.away():
            return  # small talk waits until he's back at the desk; something due tonight doesn't
        initiative.raised(state, topic, clock)  # first: a failed send must not come back every tick
        self._save_state()
        line = await self.writer.write(topic.moment, now)
        await self.herald.deliver(line, line, now, kind="check-in")
        if topic.key.startswith("diary:") and self.cfg.diary_path:
            diary.drop_follow_up(self.cfg.diary_path, topic.source)

    def _topics(self, now: datetime):
        """What there is to talk about. A generator: nothing is read unless it's a moment to speak at all."""
        from sommus.interfaces.voice import say_courses

        with contextlib.suppress(Exception):
            due = campus.cached(campus.schedule_path()).due_within(now, 1)
            yield from initiative.due_topics(
                [(say_courses(d.what, self.say_as), d.due, campus.clock(d.due)) for d in due], now
            )
        if self.cfg.diary_path:
            known = diary.entries(self.cfg.diary_path)
            yield from initiative.follow_up_topics([f.text for _, f in diary.open_follow_ups(known, now.date())])
        with contextlib.suppress(Exception):
            ranked, _added = campus.task_sections(campus.todo_path())
            yield from initiative.todo_topics(ranked)

    async def supplement_nudges(self, now: datetime) -> None:
        """At each supplement slot, nudge only about what today's rows in the vault's Supplement Log lack."""
        settings = config.section("supplements")
        if not settings.get("enabled") or not settings.get("slots"):
            return
        if settings.get("events") and not settings.get("clock_too"):
            return  # supplements come from moments now (supplements.SupplementWatcher), not the clock
        done = set(self.state.get("supplements", []))
        due = supplements.slots_due(settings["slots"], now, int(settings.get("window_minutes", 120)), done)
        if not due:
            return
        vault = Path(os.environ.get("SOMMUS_VAULT_PATH", "~/Documents/Jashans_Brain")).expanduser()
        try:
            text = (vault / settings.get("log", "Nutrition/Supplement Log.md")).read_text()
        except OSError as e:
            self.log(f"Supplements: can't read the log ({e.__class__.__name__}); will retry")
            return  # not marked done: the next tick tries again, inside the window
        if await self.busy(now):  # in class or an event: the slot's window stays open, so it comes when it is over
            return
        taken = supplements.taken_on(text, now.date())
        for slot in due:
            done.add(supplements.key_for(slot, now))
            misses = self.state.setdefault("supp_misses", {})
            lacking = supplements.missing(slot["items"], taken)
            quiet = supplements.backed_off(misses, lacking, now.date())
            supplements.update_misses(misses, slot["items"], taken, now.date())
            held = self.state.setdefault("supp_held", {"day": "", "items": []})
            if held["day"] != now.date().isoformat():
                held.update(day=now.date().isoformat(), items=[])
            if quiet and slot is not settings["slots"][-1]:
                held["items"] += lacking  # ignored for days: said once, with the day's last slot, not one per slot
                continue
            own = lacking
            if slot is settings["slots"][-1]:
                lacking = own + [i for i in supplements.missing(held["items"], taken) if i not in own]
            if lacking:
                template = supplements.spoken(slot, own, self.phrases) if own and not quiet else ""
                spoken, text = template, supplements.written(slot, lacking, now)
                if template:
                    spoken = await self.writer.write(supplements.moment(slot, own, misses, template), now)
                    if spoken != template and lacking == own:
                        text = spoken
                self.state["supp_pending"] = {
                    "items": list(lacking),
                    "scheduled": [item for s in settings["slots"] for item in s.get("items", [])],
                }
                buttons = [[("✅ Took them", "supp:took"), ("Skip", "supp:skip")]]
                await self.herald.deliver(text, spoken, now, kind="supplements", buttons=buttons)
        self.state["supplements"] = sorted(done)[-40:]
        self._save_state()

    async def greet(self, schedule: campus.Schedule, now: datetime, morning: datetime) -> None:
        """The first time the Mac is awake on a morning (after quiet hours, before noon), say good morning and
        what's first. The written brief went to Telegram at its time either way; this is only ever spoken.

        The line is made once a day and kept in the state: a busy or muted Mac retries the same text, never a new
        one. It is dropped once the first class has started."""
        today = now.date().isoformat()
        if self.state.get("greeted") == today or now < morning or now.hour >= 12:
            return
        starts = [s.start for s in schedule.on(now.date())]
        if starts and now >= min(starts):
            self._greeting_done(today, "dropped: the first class has started")
            return
        if not self.herald.can_speak(now):
            return
        if time.monotonic() - self._greet_tried < GREET_RETRY_SECONDS:
            return  # busy or muted: ask again in a while, not every tick
        greeting = self.state.get("greeting") or {}
        if greeting.get("day") != today:
            weather = await asyncio.to_thread(self._weather)
            gym = brief.gym_today(config.section("gym"), now.date())
            line = brief.spoken_morning(schedule, now, self.say_as, self.phrases, self.cfg.user, weather, gym)
            line = await self.writer.write(initiative.Moment("good morning, said out loud", line, line), now)
            greeting = self.state["greeting"] = {"day": today, "text": line}
            self._save_state()
        line = greeting["text"]
        if greeting.get("muted") and await self.herald.is_muted():
            self._greet_tried = time.monotonic()
            return  # muted and told Telegram already: wait for the mute state to change
        self._greet_tried = time.monotonic()
        if await self.herald.say(line, now):
            self.record_said("greeting", line, "spoken")
            self._greeting_done(today)
            return
        why = self.herald.outcome
        if why == "muted" and self.state.get("brief") == today:
            # The 07:00 brief already listed the day on Telegram; a second message with the same classes was
            # noise (2026-11-27). Spoken is the only reason the greeting exists.
            self._greeting_done(today, "muted, and the brief already went to Telegram")
            return
        if why == "muted" and not greeting.get("muted"):
            greeting["muted"] = True
            await self.tell(line)
            self.record_said("greeting", line, "telegram (muted)")
            self._save_state()
        elif why in ("busy", "failed") and greeting.get("last") != why:
            greeting["last"] = why
            self.record_said("greeting", line, f"not said ({why}); will retry")
            self._save_state()

    def _greeting_done(self, today: str, note: str = "") -> None:
        if note and (text := (self.state.get("greeting") or {}).get("text")):
            self.record_said("greeting", text, note)
        self.state["greeted"] = today
        self.state.pop("greeting", None)
        self._save_state()

    async def fire_reminders(self, now: datetime) -> None:
        if not self.reminders:
            return
        for reminder, late in self.reminders.take_due(now):
            if self.wakeups and wakeup.owns(reminder):
                await self.wakeups.start(reminder, late, now)
                continue
            if reminder.action:
                await self.run_scheduled(reminder, late)
                continue
            note = f" (meant for {reminder.when():%-I:%M %p})" if late else ""
            spoken = brief.spoken_reminder(reminder.title, self.phrases, reminder.when() if late else None)
            # Telegram always: the phone keeps it, and he may not be at the awake Mac. Spoken too when it can be.
            await self.herald.deliver(f"⏰ {reminder.title}{note}", spoken, now, telegram_too=True, kind="reminder")
            self.log(f"Reminder sent: {reminder.title}")
        if self.wakeups:
            await self.wakeups.tick(now)  # the next ring of one that's going, or its end

    async def run_scheduled(self, reminder, late: bool) -> None:
        """A timed action ("turn off the lamp in 5 minutes"): run it, then say on Telegram how it went. Never
        spoken: the lamp going off at 1 AM shouldn't come with a voice."""
        tool, args = reminder.action.get("tool", ""), dict(reminder.action.get("args") or {})
        result = await self.hub.call(tool, args)
        fallback = {"plug_on": "ble_plug_on", "plug_off": "ble_plug_off"}.get(tool)
        if result.is_error and fallback and self.hub.tier(fallback) is not None:
            result = await self.hub.call(fallback, {})  # the cloud can't reach it: the Mac's Bluetooth might
        note = f" ({reminder.when():%-I:%M %p} was the time; I was late)" if late else ""
        if result.is_error:
            text = f'⏰ Couldn\'t do "{reminder.title}": {plain_error(result.text)}'
        else:
            text = f"⏰ {reminder.title}, as you asked{note}."
        await self.tell(text)
        self.log(f"Scheduled {tool}: {'failed: ' + result.text[:120] if result.is_error else 'done'}")

    async def copy_contacts(self) -> None:
        """While the Mac is awake, refresh the server's copy of its Contacts."""
        if not self.contacts or not self.hub.reachable("laptop"):
            return
        listing = await self.hub.call_on("laptop", "list_contacts", {})
        if not listing.is_error and (count := self.contacts.replace(listing.text, datetime.now())):
            self.log(f"Copied {count} contacts from the Mac")
            self.state["contacts_at"] = time.time()
            self._save_state()

    async def write_diary(self, now: datetime, clock: datetime | None = None) -> None:
        """Once a night, the day's turns become a diary entry (brain/diary.py). `now` is aware; `clock` is the
        naive local time the turn log is written in (the server's own clock)."""
        settings = config.section("memory")
        if not self.cfg.diary_path:
            return
        with contextlib.suppress(Exception):
            now = now.astimezone(campus.cached(campus.schedule_path()).zone)
        at = settings.get("diary_at", "03:30")
        due = brief.due_at(at, now.date(), now.tzinfo)
        today = now.date().isoformat()
        if not (now >= due and self.state.get("diary") != today and (now - due).total_seconds() < 3 * 3600):
            return
        self.state["diary"] = today
        self._save_state()
        budget = self.brain.budget
        if self.store.cost_month() >= budget.monthly_usd * budget.cheap_at:
            self.log("Diary skipped: the month's budget is nearly spent")
            return
        clock = clock or datetime.now()
        until = clock.isoformat(timespec="seconds")
        since = self.state.get("diary_upto") or (clock - timedelta(days=1)).isoformat(timespec="seconds")
        day = diary.day_for(now, at)
        written = await diary.write_day(
            self.store,
            self.brain.client,
            settings.get("diary_model", "claude-haiku-5-5"),
            self.cfg.diary_path,
            self.cfg.memory_path,
            day,
            since,
            until,
            self.cfg.name,
            self.cfg.user,
        )
        self.state["diary_upto"] = until
        self._save_state()
        if written.entry or written.facts:
            extra = f", {len(written.facts)} new fact(s)" if written.facts else ""
            self.log(f"Diary: wrote {day} (${written.cost_usd:.4f}{extra})")

    async def run_waiting(self) -> None:
        """Mac actions that waited for the Mac to wake (brain/later.py): run them now if it's back."""
        for line in await self.hub.run_waiting():
            self.log(line)
            await self.tell(line)

    async def still_asleep(self, now: datetime) -> None:
        """Once a day while hard sleep is on, one silent Telegram line saying so. Hard sleep otherwise sends
        nothing at all, and it stayed on for 9 days without him knowing (Dec 6 to 15). Only from the day after it
        started, and not before `[sleep] note_at` (default 09:00, after the night's quiet hours)."""
        if not self.bot:
            return
        since = self.sleep.since
        local = now.replace(tzinfo=None)
        today = local.date().isoformat()
        at = brief.due_at(config.section("sleep").get("note_at", "09:00"), local.date(), None)
        if self.state.get("asleep_note") == today or local < at.replace(tzinfo=None):
            return
        if since is not None and since.replace(tzinfo=None).date() >= local.date():
            return  # went to sleep today: he knows
        self.state["asleep_note"] = today
        self._save_state()
        line = sleepmode.still_asleep_line(since, local)
        for chat in self.bot.allowed:
            with contextlib.suppress(Exception):
                await self.bot.say(chat, line, silent=True)
        self.log("Hard sleep: sent the daily still-asleep line")

    async def scheduler(self) -> None:
        while True:
            if self.sleep.asleep:  # no brief, nudges, reminders, plug timers or diary until woken
                try:
                    await self.still_asleep(datetime.now().astimezone())
                except Exception as e:
                    self.log(f"Still-asleep note: {type(e).__name__}: {e}")
                await asyncio.sleep(TICK_SECONDS)
                continue
            now = datetime.now().astimezone()
            try:
                await self.tick(now)
                await self.check_mac(now)
                await self.fire_reminders(now.replace(tzinfo=None))
                await self.run_waiting()
                if time.time() - self.state.get("contacts_at", 0) > CONTACTS_EVERY_SECONDS:
                    await self.copy_contacts()
                if time.monotonic() - self._activity_at > ACTIVITY_EVERY_SECONDS:
                    self._activity_at = time.monotonic()
                    self.write_activity(now.replace(tzinfo=None))  # same thread: SQLite refuses another
            except Exception as e:
                self.log(f"Scheduler: {type(e).__name__}: {e}")
            try:  # apart from the rest: a failed model call mustn't hold up reminders
                await self.write_diary(now)
            except Exception as e:  # not retried tonight; tomorrow's run picks these turns up
                self.log(f"Diary: {type(e).__name__}: {e}")
            await asyncio.sleep(TICK_SECONDS)

    # -- the vault

    async def vault_sync(self) -> None:
        """The vault here is a clone: pull what the Mac pushed, push what Sommus wrote (to-dos, memories)."""
        vault = Path(os.environ.get("SOMMUS_VAULT_PATH", "~/Documents/Jashans_Brain")).expanduser()
        while True:
            try:
                await asyncio.to_thread(sync_vault, vault, self.log)
            except Exception as e:  # a hung pull (TimeoutExpired) used to end this task, and gather() with it
                self.log(f"Vault sync: {type(e).__name__}: {e}")
            await asyncio.sleep(VAULT_SYNC_SECONDS)


def sync_vault(vault: Path, log=print) -> None:
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True, timeout=60)

    if not (vault / ".git").exists():
        return
    if git("status", "--porcelain").stdout.strip():
        git("add", "-A")
        git("commit", "-q", "-m", "Sommus: notes from the always-on brain")
    pulled = git("pull", "--rebase", "--autostash", "-q")
    if pulled.returncode != 0:
        git("rebase", "--abort")
        # A rebase stops at the first clashing note and retries forever (the phone couldn't write the vault for
        # hours on 2026-11-05). A merge with `*.md merge=union` (.gitattributes) keeps both sides' lines instead.
        pulled = git("pull", "--no-rebase", "--no-edit", "-q")
        if pulled.returncode != 0:
            git("merge", "--abort")
            log(f"Vault pull failed, left as is: {(pulled.stderr or pulled.stdout).strip()[:200]}")
            return
    branch = git("status", "-sb").stdout.splitlines()
    if branch and "ahead" in branch[0]:
        pushed = git("push", "-q")
        if pushed.returncode != 0:
            log(f"Vault push failed: {pushed.stderr.strip()[:200]}")


def home_zone() -> ZoneInfo:
    return ZoneInfo(config.section("fastpath").get("timezone", "America/Toronto"))


def pin_local_time(zone: str) -> bool:
    """Make naive local times (reminders' due times, the prompt's clock stamp) Jashan's, not the VM's: a cloud
    server defaults to UTC, which would ring a 21:30 reminder at 17:30 in Waterloo. True if it changed."""
    if os.environ.get("TZ") == zone:
        return False
    before = datetime.now().astimezone().utcoffset()
    os.environ["TZ"] = zone
    time.tzset()
    return datetime.now().astimezone().utcoffset() != before


async def serve(log=print) -> None:
    import uvicorn

    from sommus.interfaces import telegram as tg

    zone = home_zone()
    if pin_local_time(zone.key):
        log(f"Server clock was not on Jashan's time: using {zone.key} for local times")
    cfg = config.load()
    store = Store(cfg.data_dir / "sommus.db")
    phone = Phone(zone, state=cfg.data_dir / "phone.json")
    settings = config.deploy()
    waits = config.section("mac_queue")
    later = Later(cfg.data_dir / "mac_queue.json", waits.get("tools", []), cfg.pin_tools, waits.get("hours", 24))
    async with NodeHub(cfg.nodes, Policy(cfg.overrides), later=later) as hub:
        from mcp import Client

        reminders = Reminders(cfg.data_dir / "reminders.json")
        contacts = ContactBook(cfg.data_dir / "contacts.txt")
        wakeups = wakeup.WakeUps(reminders, hub, cfg.data_dir, config.section("wakeup"), cfg.user,
                                 phone_alarm=phone.backup_alarm)  # fmt: skip
        await hub.add("phone", Client(phone.node()))
        await hub.add("reminders", Client(reminders.node()))
        await hub.add("wakeup", Client(wakeups.node()))
        await hub.add("contacts", Client(contacts.node()))
        if hub.other_macs():  # use_mac: the model picks the Air or the Pro for a request's Mac tools
            from sommus import devices

            await hub.add("macs", Client(devices.macs_node(hub.other_macs())))
        scene_book = scenes.Scenes()  # run_scene / list_scenes; its hooks are filled in by Server
        await hub.add("scenes", Client(scene_book.node()))
        from sommus import calendars

        calendar = None
        if links := calendars.urls():  # CALENDAR_ICS_URLS in .env: Google's secret iCal addresses
            calendar = calendars.Calendars(links)
            await hub.add("calendar", Client(calendar.node()))
        for name, why in hub.unreachable.items():
            log(f"Node '{name}': {why}")
        server = Server(
            cfg, hub, store, phone, log, reminders, contacts, calendar, wakeups=wakeups, scene_book=scene_book
        )
        tasks = [asyncio.create_task(server.scheduler()), asyncio.create_task(server.vault_sync())]
        # SOMMUS_TELEGRAM=off: a test run while a Mac session still polls the bot (two pollers break both).
        if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("SOMMUS_TELEGRAM") != "off":
            token, allowed = tg.credentials()
            server.bot = tg.Bot(token, allowed, server.brain, store, cfg, sleep=server.sleep)
            server.bot.on_button = server.button_pressed
            log(f"Telegram: @{await server.bot.whoami()} for {len(allowed)} chat(s)")
            tasks.append(asyncio.create_task(server.bot.run(log)))
        host, port = settings["server_host"], int(settings["api_port"])
        api = uvicorn.Server(uvicorn.Config(server.app(), host=host, port=port, log_level="warning"))
        tasks.append(asyncio.create_task(api.serve()))
        log(f"Sommus is up: {len(hub.api_tools())} tools · /ask on {settings['server_host']}:{settings['api_port']}")
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            if server.bot:
                await server.bot.close()
