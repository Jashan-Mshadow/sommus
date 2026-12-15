"""The stranger protocol (Jarvis goal C): someone Sommus doesn't know walks in.

1. The camera adapter publishes `UnknownPersonEntered` only after `min_seconds` of a confident, frontal face that
   matches nobody (never a back view or a blur): `guard()` checks it again here.
2. Sommus says, out loud: "Welcome to Jashan's room. I don't know you yet. Who are you?" (never at night: then
   Telegram alone), and at the same moment sends Jashan one snapshot on Telegram with three buttons:
   Known, let them in / Guest / Not OK. The snapshot is the only frame that ever leaves the Mac, only to his own
   Telegram, and it is not kept.
3. "Known" or "Guest": the person is enrolled at that level (people.py) with the face from the event, and Sommus
   behaves normally; guests get only the low-risk tools (people.GUEST_TOOLS, enforced in code).
   "Not OK", or no answer within `answer_seconds`: Sommus stays quiet, logs it, and does nothing outward.
4. When Jashan is in the room and says "that's my friend" (or "she's my sister"), that counts as "Known".

Nothing here touches the camera or the network itself: speaking, sending and the clock are passed in, so it is
tested with fake events (tests/test_stranger.py).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from sommus.events import EventBus, UnknownPersonEntered
from sommus.people import People

GREETING = "Welcome to Jashan's room. I don't know you yet. Who are you?"
BUTTONS = (("Known, let them in", "known"), ("Guest", "guest"), ("Not OK", "no"))
# "that's my friend", "she's my sister Didi", "it's okay, he's my roommate", "this is my cousin Raj"
APPROVAL = re.compile(
    r"^\W*(?:(?:it'?s|its)\s+(?:ok(?:ay)?|fine|alright)[\s,]+)?(?:that'?s|this is|she'?s|he'?s|they'?re|it'?s)\s+"
    r"(?:my\s+)?(?P<who>friend|sister|brother|mom|mum|dad|cousin|roommate|girlfriend|boyfriend|partner|"
    r"classmate|teammate|guest|aunt|uncle|grandma|grandpa)(?:\s+(?P<name>[A-Za-z][\w'-]*))?[.!\s]*$",
    re.I,
)
GUEST_WORDS = {"guest", "classmate", "teammate"}


@dataclass
class Visit:
    visit_id: str
    seen: datetime
    face: tuple[float, ...] | None
    answer: str = ""  # "known", "guest", "no", "timeout", "" while waiting
    name: str = ""
    task: asyncio.Task | None = field(default=None, repr=False)


@dataclass
class Settings:
    min_seconds: float = 4.0  # a confident unknown face this long before anything happens
    min_quality: float = 0.6  # sharp, frontal, big enough (the detector's 0..1 score)
    answer_seconds: float = 180.0  # no answer by then = "Not OK"
    repeat_minutes: float = 30.0  # the same stranger isn't greeted again within this


class StrangerProtocol:
    def __init__(
        self,
        bus: EventBus,
        people: People,
        *,
        say: Callable[[str], Awaitable[bool]],
        send_photo: Callable[[bytes | None, str, list[list[tuple[str, str]]]], Awaitable[None]],
        tell: Callable[[str], Awaitable[None]],
        night: Callable[[], bool] = lambda: False,
        settings: Settings | None = None,
        log: Callable[[str], None] = print,
        clock: Callable[[], datetime] = datetime.now,
    ):
        self.bus, self.people = bus, people
        self.say, self.send_photo, self.tell, self.night = say, send_photo, tell, night
        self.settings = settings or Settings()
        self.log, self.clock = log, clock
        self.visits: dict[str, Visit] = {}
        self.enabled = True  # the hard off switch: `[camera] strangers = false`
        bus.subscribe(UnknownPersonEntered, self.on_unknown)

    def guard(self, event: UnknownPersonEntered) -> str:
        """'' if the event is solid enough to act on, else why not (for the log)."""
        if event.seconds_seen < self.settings.min_seconds:
            return f"seen only {event.seconds_seen:.1f} s"
        if event.face_quality < self.settings.min_quality:
            return f"face quality {event.face_quality:.2f} (a back view or a blur)"
        if event.face is not None and self.people.recognize(face=event.face).known:
            return "matches someone enrolled after all"
        for visit in self.visits.values():
            fresh = (self.clock() - visit.seen).total_seconds() < self.settings.repeat_minutes * 60
            if fresh and event.face is not None and visit.face is not None:
                import numpy as np

                a, b = np.asarray(event.face, dtype=float), np.asarray(visit.face, dtype=float)
                if float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) or 1)) >= self.people.thresholds["face"]:
                    return "already greeted"
        return ""

    async def on_unknown(self, event: UnknownPersonEntered) -> None:
        if not self.enabled:
            return
        if why := self.guard(event):
            self.log(f"Stranger check skipped: {why}")
            return
        visit = Visit(event.visit_id or f"v{len(self.visits) + 1}", self.clock(), event.face)
        self.visits[visit.visit_id] = visit
        spoken = False
        if not self.night():
            spoken = await self.say(GREETING)
        caption = (
            f"Someone I don't know is in your room ({visit.seen:%-I:%M %p})."
            + (" I asked who they are." if spoken else " I said nothing out loud.")
            + " Who is it?"
        )
        buttons = [[(label, f"who:{visit.visit_id}:{answer}") for label, answer in BUTTONS]]
        await self.send_photo(event.snapshot, caption, buttons)
        self.log(f"Stranger {visit.visit_id}: greeted={spoken}, asked on Telegram")
        visit.task = asyncio.create_task(self._wait(visit))

    async def _wait(self, visit: Visit) -> None:
        try:
            await asyncio.sleep(self.settings.answer_seconds)
        except asyncio.CancelledError:
            return
        if not visit.answer:
            visit.answer = "timeout"
            self.log(f"Stranger {visit.visit_id}: no answer, treated as Not OK; staying quiet")

    async def answer(self, visit_id: str, answer: str, name: str = "") -> str:
        """A Telegram button (or his spoken approval). Returns the line to show him."""
        visit = self.visits.get(visit_id)
        if visit is None:
            return "That visit is too old to answer now."
        if visit.answer and visit.answer != "timeout":
            return f"Already answered: {visit.answer}."
        if visit.task is not None:
            visit.task.cancel()
        visit.answer = answer
        if answer == "no":
            self.log(f"Stranger {visit_id}: Not OK; staying quiet, nothing outward")
            return "Okay. I'll stay quiet and do nothing for them. It's in the log."
        level = "guest" if answer == "guest" else "known"
        who = name.strip() or ("Guest" if level == "guest" else "Friend")
        if visit.face is not None:
            label = who if name else f"{who} {visit.seen:%b %-d %H:%M}"
            self.people.enroll(label, level=level, face=visit.face, aliases=[who.lower()] if name else [])
        visit.name = who
        if not self.night():  # consent, out loud: they hear that they're being remembered and how to undo it
            await self.say(
                f"Nice to meet you{', ' + name if name else ''}. I'll remember your face, only on this Mac. "
                "Ask Jashan if you'd like me to forget it."
            )
        if answer == "guest":
            return "Guest it is: music, lights and the fan only. Nothing personal."
        return f"Okay, I'll remember them{' as ' + name if name else ''}."

    async def heard(self, text: str) -> str | None:
        """Jashan, in the room: "that's my friend" approves the newest waiting visit. None if it isn't that."""
        m = APPROVAL.match(text)
        if not m:
            return None
        waiting = [v for v in self.visits.values() if v.answer in ("", "timeout")]
        if not waiting:
            return None
        visit = max(waiting, key=lambda v: v.seen)
        who, name = m.group("who").lower(), (m.group("name") or "").strip()
        answer = "guest" if who in GUEST_WORDS else "known"
        label = name or who
        reply = await self.answer(visit.visit_id, answer, label)
        await self.tell(f"You approved the visitor in person ({label}).")
        return reply


def parse_button(data: str) -> tuple[str, str] | None:
    """'who:v1:known' -> ('v1', 'known')."""
    parts = data.split(":")
    if len(parts) == 3 and parts[0] == "who" and parts[2] in ("known", "guest", "no"):
        return parts[1], parts[2]
    return None
