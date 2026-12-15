"""The decision step: should Sommus speak up about this event, how, and when? (docs/decisions/0016)

Plain rules, in a fixed order, so every decision can be explained in one line and logged; scored against labelled
situations in `evals/attention.toml` (`sommus eval attention`). Later this is a training target for his own model.

Routes: `speak` now (the Mac, through the herald), `telegram` (silently at night), `later` (said the next time
he talks to Sommus), `drop` (logged, nothing said).
"""

from __future__ import annotations

import tomllib
from collections import Counter
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path

from sommus import events


class Route(StrEnum):
    SPEAK = "speak"
    TELEGRAM = "telegram"
    LATER = "later"
    DROP = "drop"


URGENCY = ("low", "normal", "high", "critical")


@dataclass(frozen=True)
class Situation:
    """What attention needs to know besides the event. Every field has a safe default."""

    urgency: str = "normal"
    personal: bool = False  # supplements, stress, his schedule: never said in front of a guest
    ephemeral: bool = False  # only worth saying right now ("welcome back"): if it can't be now, it's dropped
    night: bool = False
    hard_sleep: bool = False
    quiet_mode: bool = False
    busy: bool = False  # a class or a calendar event
    headphones: bool = False
    guest_present: bool = False
    he_is_here: bool = True  # in the room with the Mac (camera / presence); unknown counts as here
    conversation_open: bool = False
    spoke_seconds_ago: float = 1e9
    enabled: bool = True


@dataclass(frozen=True)
class Decision:
    route: Route
    why: str


RECENT_SECONDS = 60


def _at_least(urgency: str, level: str) -> bool:
    return URGENCY.index(urgency) >= URGENCY.index(level)


def decide(s: Situation) -> Decision:
    """The rules, first match wins (docs/decisions/0016 §2)."""
    if not s.enabled:
        return Decision(Route.DROP, "attention is switched off")
    if s.hard_sleep:
        if s.urgency == "critical":
            return Decision(Route.TELEGRAM, "hard sleep, but it's a safety matter")
        return Decision(Route.DROP, "hard sleep: nothing is said or sent")
    if s.urgency == "critical":
        if s.he_is_here and not s.night and not s.busy:
            return Decision(Route.SPEAK, "safety: say it now")
        return Decision(Route.TELEGRAM, "safety, and he can't be told out loud")

    def wait() -> Decision:  # a line that can wait, unless it only made sense this moment
        if s.ephemeral:
            return Decision(Route.DROP, "only worth saying right now, and now isn't a good moment")
        return Decision(Route.LATER, why_wait)

    if s.night:
        if _at_least(s.urgency, "normal"):
            return Decision(Route.TELEGRAM, "night: no sound, Telegram silently")
        why_wait = "night, and it can wait"
        return wait()
    if not s.he_is_here:
        if _at_least(s.urgency, "normal"):
            return Decision(Route.TELEGRAM, "he isn't in the room")
        why_wait = "he isn't in the room, and it can wait"
        return wait()
    if s.busy and not s.headphones:
        if _at_least(s.urgency, "high"):
            return Decision(Route.TELEGRAM, "in class: it can't be said out loud, and it matters")
        if s.urgency == "normal":
            return Decision(Route.TELEGRAM, "in class: Telegram instead")
        why_wait = "in class, and it can wait"
        return wait()
    if s.busy and s.urgency == "low":
        why_wait = "in class with headphones: only what matters is said"
        return wait()
    if s.guest_present and s.personal:
        why_wait = "personal, and a guest is in the room"
        return wait()
    if s.quiet_mode:
        if _at_least(s.urgency, "normal"):
            return Decision(Route.TELEGRAM, "quiet mode")
        why_wait = "quiet mode, and it can wait"
        return wait()
    if s.conversation_open or s.spoke_seconds_ago < RECENT_SECONDS:
        if s.urgency == "low":
            why_wait = "already talking: it waits for a gap"
            return wait()
        return Decision(Route.SPEAK, "already talking, but it matters: next in line")
    return Decision(Route.SPEAK, "a good moment")


# --------------------------------------------------------------------------- from an event to a situation

URGENCY_OF = {
    "ObjectDropped": ("normal", False),
    "DeviceOnRoomEmpty": ("normal", False),
    "SupplementDue": ("normal", True),
    "PersonEntered": ("low", False),  # "welcome back": ephemeral, set in situation_for
    "PersonLeft": ("low", False),
    "UnknownPersonEntered": ("high", False),
    "SatDownToEat": ("low", True),
    "EnteredRoom": ("low", False),
}
CRITICAL_DEVICES = {"stove", "oven", "iron", "heater", "space heater", "hair straightener"}


def situation_for(event: events.Event, **state) -> Situation:
    """The event's own urgency and privacy, plus the current state of the room and of Sommus."""
    urgency, personal = URGENCY_OF.get(event.kind, ("normal", False))
    if isinstance(event, events.DeviceOnRoomEmpty) and event.device.lower() in CRITICAL_DEVICES:
        urgency = "critical"
    ephemeral = event.kind in ("PersonEntered", "PersonLeft", "EnteredRoom")
    return Situation(urgency=urgency, personal=personal, ephemeral=ephemeral, **state)


# ------------------------------------------------------------------------------------------------- the eval

EVAL_PATH = Path(__file__).resolve().parents[2] / "evals" / "attention.toml"
SITUATION_FIELDS = {f.name for f in fields(Situation)}


@dataclass
class EvalResult:
    total: int = 0
    right: int = 0
    wrong: list[tuple[str, str, str, str]] = field(default_factory=list)  # (name, expected, got, why)
    confusion: Counter = field(default_factory=Counter)

    @property
    def accuracy(self) -> float:
        return self.right / self.total if self.total else 0.0

    def report(self) -> str:
        lines = [f"Attention eval: {self.right}/{self.total} right ({self.accuracy:.0%})."]
        spoke_wrongly = sum(n for (want, got), n in self.confusion.items() if got == "speak" and want != "speak")
        missed = sum(n for (want, got), n in self.confusion.items() if want == "speak" and got != "speak")
        lines.append(f"Spoke when it shouldn't: {spoke_wrongly}. Stayed quiet when it should have spoken: {missed}.")
        for name, want, got, why in self.wrong:
            lines.append(f"  ✗ {name}: wanted {want}, got {got} ({why})")
        return "\n".join(lines)


def run_eval(path: Path = EVAL_PATH) -> EvalResult:
    cases = tomllib.loads(path.read_text())["case"]
    result = EvalResult()
    for case in cases:
        state = {k: v for k, v in case.items() if k in SITUATION_FIELDS}
        want = case["expect"]
        got = decide(Situation(**state))
        result.total += 1
        result.confusion[(want, got.route.value)] += 1
        if got.route.value == want:
            result.right += 1
        else:
            result.wrong.append((case["name"], want, got.route.value, got.why))
    return result


# ------------------------------------------------------------------------------------- events to words to routes


def line_for(event: events.Event) -> str:
    """What a person next to him would say about this event. '' for events that aren't said."""
    match event:
        case events.ObjectDropped(label=label):
            return f"Hey, you dropped your {label}." if label else "Hey, you dropped something."
        case events.DeviceOnRoomEmpty(device=device):
            return f"You left the {device or 'plug'} on."
        case events.SupplementDue(reason=reason, items=items):
            return reason or f"Supplements: {', '.join(items)} not logged yet."
        case events.PersonEntered(name=name) if name:
            return f"Welcome back, {name}."
    return ""


class Responder:
    """Subscribes to the events that can be said, asks `decide`, and hands the line to `deliver(route, line, event)`
    (speak through the herald, or Telegram). `later` lines wait for the next time he talks to Sommus; every
    decision goes to `log` with its reason."""

    KINDS = (events.ObjectDropped, events.DeviceOnRoomEmpty, events.SupplementDue, events.PersonEntered)

    def __init__(self, bus: events.EventBus, state, deliver, log=print, keep_later: int = 5):
        self.state, self.deliver, self.log = state, deliver, log
        self.later: list[str] = []
        self.keep_later = keep_later
        self.decisions: list[tuple[str, Decision]] = []
        for kind in self.KINDS:
            bus.subscribe(kind, self.on_event)

    async def on_event(self, event: events.Event) -> None:
        line = line_for(event)
        if not line:
            return
        decision = decide(situation_for(event, **self.state()))
        self.decisions.append((event.kind, decision))
        self.log(f"Attention: {event.kind} → {decision.route} ({decision.why})")
        if decision.route is Route.LATER:
            self.later = [*self.later, line][-self.keep_later :]
        elif decision.route in (Route.SPEAK, Route.TELEGRAM):
            await self.deliver(decision.route, line, event)

    def take_later(self) -> list[str]:
        """The lines that waited, oldest first, cleared once taken (said at the start of his next turn)."""
        waiting, self.later = self.later, []
        return waiting
