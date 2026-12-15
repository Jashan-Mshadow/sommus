"""Events instead of clocks: what is happening in the room, as typed events on a small in-process bus.

Sources (the camera adapter, plug wattage, the Mac, the calendar) publish; listeners (the attention step, the
stranger protocol, supplements-as-events) subscribe. A source never decides whether Sommus speaks: that is
attention.py's job. Nothing here calls a model or touches a camera, so all of it is tested with `FakeSource`.

Privacy: events carry text and numbers. The one exception is `UnknownPersonEntered.snapshot`, a JPEG the stranger
protocol may send to Jashan's own Telegram; it is never written to disk and `EventLog` never keeps it.
See docs/decisions/0016-events-not-clocks.md.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, fields
from datetime import datetime

# ---------------------------------------------------------------------------------------------------- the events


@dataclass(frozen=True)
class Event:
    at: datetime = field(default_factory=datetime.now, kw_only=True)
    source: str = field(default="", kw_only=True)  # "camera", "plug", "mac", "calendar", "fake"

    @property
    def kind(self) -> str:
        return type(self).__name__

    def describe(self) -> str:
        """One line of text for the rolling log ("what was I just doing?"). Never an image."""
        parts = []
        for f in fields(self):
            if f.name in ("at", "source") or f.name == "snapshot":
                continue
            value = getattr(self, f.name)
            if value not in (None, "", 0, 0.0, False):
                parts.append(f"{f.name}={value}")
        return f"{self.at:%H:%M:%S} {self.kind}" + (f" ({', '.join(parts)})" if parts else "")


@dataclass(frozen=True)
class PersonEntered(Event):
    name: str = ""  # "" when not recognised (see UnknownPersonEntered for strangers)
    person_id: str = ""
    confidence: float = 0.0
    room: str = "room"


@dataclass(frozen=True)
class PersonLeft(Event):
    name: str = ""
    person_id: str = ""
    room: str = "room"


@dataclass(frozen=True)
class UnknownPersonEntered(Event):
    """A confident face that matches nobody enrolled, seen for `seconds_seen` (the detector's false-alarm guard)."""

    visit_id: str = ""
    seconds_seen: float = 0.0
    face_quality: float = 0.0  # 0..1: sharp, frontal and big enough; a back view or a blur scores low
    face: tuple[float, ...] | None = field(default=None, repr=False)  # the embedding, for enrolling on "Known"
    snapshot: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ObjectDropped(Event):
    label: str = ""  # "phone", "glasses"
    where: str = ""  # "floor by the desk"


@dataclass(frozen=True)
class DeviceOnRoomEmpty(Event):
    device: str = ""  # "fan"
    watts: float = 0.0
    empty_for: float = 0.0  # seconds since the last person left


@dataclass(frozen=True)
class SupplementDue(Event):
    items: tuple[str, ...] = ()
    reason: str = ""  # "in the kitchen", "sat down to eat", "slot"


@dataclass(frozen=True)
class SatDownToEat(Event):
    room: str = "kitchen"


@dataclass(frozen=True)
class EnteredRoom(Event):
    """He (the owner) walked into a room: kitchen, bedroom. From the camera's zones or a phone/BLE beacon later."""

    room: str = ""


# ------------------------------------------------------------------------------------------------------ the bus

Handler = Callable[[Event], Awaitable[None] | None]


class EventBus:
    """In-process publish/subscribe. A handler that fails is logged and skipped: one bad listener never stops the
    others or the source. Handlers run in the order they subscribed."""

    def __init__(self, log: Callable[[str], None] = lambda _line: None, keep: int = 200):
        self._handlers: dict[type[Event], list[Handler]] = {}
        self.log = log
        self.recent = EventLog(keep)

    def subscribe(self, kind: type[Event], handler: Handler) -> Callable[[], None]:
        """Listen for `kind` and its subclasses (`Event` hears everything). Returns a function that unsubscribes."""
        self._handlers.setdefault(kind, []).append(handler)

        def unsubscribe() -> None:
            if handler in self._handlers.get(kind, []):
                self._handlers[kind].remove(handler)

        return unsubscribe

    async def publish(self, event: Event) -> int:
        """Deliver to every matching handler; returns how many ran without an error."""
        self.recent.add(event)
        delivered = 0
        for kind, handlers in list(self._handlers.items()):
            if not isinstance(event, kind):
                continue
            for handler in list(handlers):
                try:
                    result = handler(event)
                    if asyncio.iscoroutine(result):
                        await result
                    delivered += 1
                except Exception as e:  # a listener's bug must never stop the source
                    self.log(f"Event handler for {event.kind} failed: {type(e).__name__}: {e}")
        return delivered


class EventLog:
    """The last few minutes as text (like MemPal: words, never pictures), for "what was I just doing?"."""

    def __init__(self, keep: int = 200):
        self.lines: deque[tuple[datetime, str]] = deque(maxlen=keep)

    def add(self, event: Event) -> None:
        self.lines.append((event.at, event.describe()))

    def since(self, minutes: float, now: datetime | None = None) -> list[str]:
        now = now or datetime.now()
        return [line for at, line in self.lines if (now - at).total_seconds() <= minutes * 60]

    def summary(self, minutes: float = 10, now: datetime | None = None) -> str:
        lines = self.since(minutes, now)
        return "\n".join(lines) if lines else f"Nothing noticed in the last {minutes:g} minutes."


# ------------------------------------------------------------------------------------------------- fake source


class FakeSource:
    """Replays (delay seconds, event) pairs onto a bus: the camera, plugs and Mac in tests, with no hardware."""

    def __init__(self, bus: EventBus, script: Iterable[tuple[float, Event]], sleep=asyncio.sleep):
        self.bus, self.script, self.sleep = bus, list(script), sleep

    async def run(self) -> int:
        sent = 0
        for delay, event in self.script:
            if delay:
                await self.sleep(delay)
            await self.bus.publish(event)
            sent += 1
        return sent


async def gather_events(bus: EventBus, kind: type[Event] = Event) -> list[Event]:
    """Test helper: a list that fills with every `kind` event published from now on."""
    seen: list[Event] = []
    bus.subscribe(kind, seen.append)
    return seen
