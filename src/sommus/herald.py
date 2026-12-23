"""Where something Sommus says first goes: out loud on the Mac when it's awake and it's a decent hour, else
Telegram.

brief.py writes the lines (a written one for the phone, a spoken one for the room); this picks the route. The
Mac's `announce` refuses when it's muted or in quiet mode, and a sleeping Mac doesn't answer, so every spoken
line that doesn't get said still reaches Telegram. Nothing here calls a model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

from sommus.brain.nodes import NodeHub
from sommus.night import clock_time, in_quiet_hours  # noqa: F401  (kept importable from here)

SAY_TIMEOUT = 10.0  # a Mac that just fell asleep can hold a request open for minutes: Telegram it instead


class Herald:
    def __init__(
        self,
        hub: NodeHub,
        tell: Callable[[str], Awaitable[None]],
        settings: dict,
        log: Callable[[str], None] = print,
        node: str = "laptop",
        busy: Callable[[datetime], Awaitable[str]] | None = None,
        record: Callable[[str, str, str], None] | None = None,
    ):
        self.hub, self.tell, self.log, self.node = hub, tell, log, node
        # In a class or a calendar event: say nothing out loud (Telegram still gets it). Spoken replies to him
        # are not nudges and don't come through here.
        self.busy = busy
        self.record = record  # (kind, text, route) -> the daily activity log
        self.outcome = ""  # why the last say() did or didn't speak: said, off, busy, muted, failed
        self.enabled = bool(settings.get("speak", True))
        start, end = settings.get("quiet_hours", ["23:00", "07:30"])
        self.quiet_from, self.quiet_until = clock_time(start), clock_time(end)

    def quiet(self, now: datetime) -> bool:
        """The nudges' own quiet hours, or night (no sound at all while he sleeps: sommus/night.py)."""
        from sommus import night

        return in_quiet_hours(now.time(), self.quiet_from, self.quiet_until) or night.is_night(
            now, data_dir=night.default_data_dir()
        )

    def can_speak(self, now: datetime) -> bool:
        return self.enabled and not self.quiet(now) and self.hub.reachable(self.node)

    async def say(self, spoken: str, now: datetime) -> bool:
        """Say it on the Mac; False when it wasn't said (asleep, muted, quiet hours or quiet mode). `outcome`
        says which: said, off (asleep, quiet hours, speaking turned off), busy, muted or failed."""
        self.outcome = "off"
        if not spoken or not self.can_speak(now):
            return False
        if self.busy and (doing := await self.busy(now)) and not await self.private_audio():
            self.outcome = "busy"
            self.log(f"Not said aloud (busy: {doing}, sound on speakers): {spoken[:80]}")
            return False
        self.outcome = "failed"
        try:
            result = await asyncio.wait_for(self.hub.call_on(self.node, "announce", {"text": spoken}), SAY_TIMEOUT)
        except TimeoutError:
            self.log("Announce: the Mac didn't answer in time")
            return False
        if result.is_error:
            if "muted" in result.text.lower():
                self.outcome = "muted"
            self.log(f"Announce: {result.text[:120]}")
            return False
        self.outcome = "said"
        self.log(f"Said on the Mac: {spoken}")
        return True

    async def is_muted(self) -> bool:
        """Whether the Mac's sound is muted right now (a cheap read, so a muted Mac isn't asked to speak over and
        over to learn it)."""
        try:
            result = await asyncio.wait_for(self.hub.call_on(self.node, "get_volume", {}), SAY_TIMEOUT)
        except TimeoutError:
            return True
        return result.is_error or "(muted)" in result.text

    async def away(self) -> bool:
        """True only when the Mac's camera is watching and nobody is in front of it (nodes/camera/presence.py). No
        camera, no answer or an older Mac: not away, so nothing is held back."""
        from sommus.nodes.camera.presence import NOBODY

        if not self.hub.reachable(self.node):
            return False
        try:
            result = await asyncio.wait_for(self.hub.call_on(self.node, "who_is_here", {}), SAY_TIMEOUT)
        except TimeoutError:
            return False
        return not result.is_error and result.text.strip() == NOBODY

    async def private_audio(self) -> bool:
        """True when the Mac's sound goes to AirPods or other headphones: then only he hears it, so a nudge may be
        spoken even in a class or an event."""
        try:
            result = await asyncio.wait_for(self.hub.call_on(self.node, "get_audio_output", {}), SAY_TIMEOUT)
        except TimeoutError:
            return False
        return not result.is_error and "(headphones)" in result.text

    async def deliver(
        self,
        text: str,
        spoken: str,
        now: datetime,
        telegram_too: bool = False,
        kind: str = "nudge",
        buttons: list[list[tuple[str, str]]] | None = None,
    ) -> bool:
        """Speak `spoken` if it can; Telegram gets `text` when it couldn't (or always, with telegram_too).
        Returns whether it was said."""
        said = await self.say(spoken, now)
        why = self.outcome
        sent = bool(text and (telegram_too or not said))
        if sent:
            await (self.tell(text, buttons) if buttons else self.tell(text))
        if self.record and (spoken or text):
            route = "spoken+telegram" if said and sent else "spoken" if said else "telegram" if sent else "not said"
            if not said and why in ("busy", "muted", "failed"):
                route += f" ({why})"  # the day note shows why it didn't reach the speakers
            self.record(kind, spoken if said else text or spoken, route)
        return said
