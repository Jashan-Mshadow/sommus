"""A guess at how stressed Jashan is, from context only (Jarvis goal D, v1). Opt-in: `[stress] enabled`, off by
default, and the guess is never shown to anyone else or sent anywhere but his own brain's prompt.

Signals, cheapest first, all free:
- an exam or a final in the next 3 days (the campus schedule and its deadlines);
- late nights: requests to Sommus between 01:00 and 05:00 on recent nights (the turn log);
- the TODO load: open tasks in the vault's TODO.md;
- his own words in the last day ("I'm cooked", "so stressed", "I'm behind").

Research on speech stress says it shows over a stretch of time, not in one clip, and that words and context together
beat either alone. So this scores the last few days, gives words plus context a bonus, and never reacts to a single
sentence. A voice-tone model (EmoNet-Voice) is a separate spike, report only.

What Sommus does with it: when the score is high, one note goes on the request (not the cached system prompt): be
short and concrete, name the next real step from his own data, no therapy-speak, and point to UW Counselling if
he says it's more than stress.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

WORDS = re.compile(
    r"\b(?:i'?m (?:so |really |actually )?(?:cooked|done for|dead|dying|screwed|fried|burnt out|burned out|"
    r"behind|panicking|overwhelmed|stressed|exhausted|so tired)|(?:so|really|super) stressed|stressing (?:out|about)|"
    r"can'?t do this|too much to do|no sleep|haven'?t slept|freaking out|losing my mind)\b",
    re.I,
)
LATE_FROM, LATE_UNTIL = 1, 5  # a request between 01:00 and 05:00 is a late night
EXAM_DAYS = 3
BUSY_TODO = 15
THRESHOLD = 0.5  # at or above: the note goes on the request
HELP = "UW Counselling Services (uwaterloo.ca/campus-wellness), or Good2Talk any time: 1-866-925-5454"


@dataclass(frozen=True)
class Signal:
    name: str  # "exam", "late", "todo", "words"
    weight: float
    detail: str


@dataclass(frozen=True)
class Stress:
    score: float
    signals: tuple[Signal, ...] = field(default_factory=tuple)

    @property
    def high(self) -> bool:
        return self.score >= THRESHOLD

    def why(self) -> str:
        return "; ".join(s.detail for s in self.signals) or "nothing stands out"


def exams_soon(schedule, now: datetime, days: int = EXAM_DAYS) -> list[str]:
    """'ECE 105 exam Fri Dec 18, 9:00' for exams and finals in the next `days` days."""
    found = []
    if schedule is None:
        return found
    with_sessions = getattr(schedule, "upcoming", None)
    if with_sessions is not None:
        for session in with_sessions(now, days):
            if str(getattr(session, "kind", "")).upper() in ("EXAM", "FINAL", "MIDTERM"):
                found.append(f"{session.course} exam {session.start:%a %b %-d, %-H:%M}")
    for deadline in getattr(schedule, "due_within", lambda *_: [])(now, days):
        if re.search(r"\b(?:final|exam|midterm)\b", deadline.what, re.I):
            found.append(f"{deadline.what} {deadline.due:%a %b %-d}")
    return found


def late_nights(times: Iterable[datetime], now: datetime, nights: int = 3) -> list[date]:
    """The nights (by the date they started on) among the last `nights` with a request between 01:00 and 05:00."""
    found = set()
    for t in times:
        if not (LATE_FROM <= t.hour < LATE_UNTIL):
            continue
        night_of = (t - timedelta(days=1)).date()
        if 0 <= (now.date() - night_of).days <= nights:
            found.add(night_of)
    return sorted(found)


def his_words(texts: Iterable[str]) -> list[str]:
    return [m.group(0) for text in texts if (m := WORDS.search(text or ""))]


def score(
    *, exams: list[str], late: list[date], open_tasks: int, words: list[str], now: datetime | None = None
) -> Stress:
    signals: list[Signal] = []
    if exams:
        signals.append(Signal("exam", min(0.5, 0.35 * len(exams)), f"{', '.join(exams[:2])} coming up"))
    if late:
        signals.append(Signal("late", min(0.3, 0.15 * len(late)), f"up past 1 AM {len(late)} of the last 3 nights"))
    if open_tasks > BUSY_TODO:
        signals.append(Signal("todo", 0.1 if open_tasks <= 25 else 0.2, f"{open_tasks} open tasks"))
    if words:
        signals.append(Signal("words", min(0.4, 0.2 * len(words)), f"he said “{words[-1]}”"))
    total = sum(s.weight for s in signals)
    if words and any(s.name != "words" for s in signals):
        total += 0.1  # words and context together: stronger than either alone
    return Stress(round(min(1.0, total), 2), tuple(signals))


def request_note(stress: Stress, user: str = "Jashan") -> str:
    """The note put on the request when the score is high; '' otherwise."""
    if not stress.high:
        return ""
    return (
        f"\n[How {user} seems right now (a guess from context, never mention a score): likely stressed. "
        f"{stress.why()}. If it fits this reply, be short and concrete: name the next real step from his own data "
        "(the exam, what's left to practise, sleep), one or two sentences, no therapy-speak, no lecture. If he says "
        f"it's more than stress, point him to {HELP}.]"
    )


def open_task_count(todo: Path) -> int:
    try:
        from sommus.brain import campus

        ranked, added = campus.task_sections(todo, backlog=False)  # someday items aren't pressure
        return len(ranked) + len(added)
    except Exception:
        return 0


def from_store(store, now: datetime, texts_hours: float = 24) -> tuple[list[datetime], list[str]]:
    """(request times of the last 4 days, his request texts of the last `texts_hours`) from the turn log."""
    since = (now - timedelta(days=4)).isoformat(timespec="seconds")
    rows = store.turns_between(since, now.isoformat(timespec="seconds"))
    times, texts = [], []
    recent = now - timedelta(hours=texts_hours)
    for started, text, _reply, _model in rows:
        try:
            at = datetime.fromisoformat(started).replace(tzinfo=None)
        except ValueError:
            continue
        if text.startswith("["):
            continue  # internal turns: diary, PIN, phrases
        times.append(at)
        if at >= recent:
            texts.append(text)
    return times, texts


class Tracker:
    """Reads the log at most every `every_minutes`; the note goes on at most one request per `note_minutes`."""

    def __init__(self, settings: dict, every_minutes: float = 30, note_minutes: float = 90):
        self.enabled = bool(settings.get("enabled", False))
        self.every = timedelta(minutes=every_minutes)
        self.note_every = timedelta(minutes=float(settings.get("note_minutes", note_minutes)))
        self.last: Stress | None = None
        self._read: tuple[datetime, list[datetime], list[str]] | None = None
        self._noted: datetime | None = None

    def current(self, store, schedule, todo: Path | None, now: datetime, text: str = "") -> Stress:
        if self._read is None or now - self._read[0] >= self.every:
            times, texts = from_store(store, now)
            self._read = (now, times, texts)
        _, times, texts = self._read
        self.last = score(
            exams=exams_soon(schedule, now),
            late=late_nights(times, now),
            open_tasks=open_task_count(todo) if todo else 0,
            words=his_words([*texts, text]),  # the request being handled isn't in the log yet
        )
        return self.last

    def note(self, store, schedule, todo: Path | None, now: datetime, user: str, text: str = "") -> str:
        if not self.enabled:
            return ""
        stress = self.current(store, schedule, todo, now, text)
        if not stress.high or (self._noted and now - self._noted < self.note_every):
            return ""
        self._noted = now
        return request_note(stress, user)
