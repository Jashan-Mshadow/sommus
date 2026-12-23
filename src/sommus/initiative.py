"""Sommus speaking first, like someone who knows him (docs/decisions/0025).

Two parts:

- `Writer` puts a nudge into words. The facts come from plain code, as before; a small model (Haiku 5.5, about
  0.02 cents a line) says them the way Sommus talks, knowing what it said lately, so no two days sound alike. What it
  writes is checked: a number that isn't in the facts, a missing must-have, or anything slow or odd, and the old
  template is used. A nudge is never late or wrong because of the writing.
- `pick` decides whether to start a conversation: ask how the quiz went, whether the thing due tonight is in, what
  happened to the to-do he keeps skipping. In the six weeks before 2026-12-16 Sommus said about 300 things first and
  not one was a question.

What was said first is also given to the brain (`note_for`), so "it went badly" gets an answer that knows what "it" is.
"""

from __future__ import annotations

import asyncio
import re
import zlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from sommus import persona
from sommus.brain import budget as spending
from sommus.brain.store import Store, Usage

MODEL = "claude-haiku-5-5"
OFFLINE = False  # tests pin it (tests/conftest.py): no model call, the templates speak
TIMEOUT_SECONDS = 6.0
TRIES = 2
MAX_CHARS = 240
LATELY = 8  # lines said first that the writer sees, so it doesn't repeat itself

SYSTEM = """You are {name}, {user}'s personal assistant, and you are about to speak to him first, without being asked.

{character}

{manner}

Write the one message, and nothing else.
- Short: under 25 words, one or two sentences, the way someone who lives with him would say it in passing. Start with
  the thing itself. No "Evening, sir", no greeting at all unless this is the good morning one, no announcing that
  you're about to say something, no summing up. "Sir" at most once in five messages, so usually not.
- Use only the facts given. Never add a time, number, place, name or event that isn't in them, and never guess how
  something went, how he feels or what he has been doing. Copy times and rooms exactly as written, in digits.
- State the weather if it matters, but give no advice about it.
- No emoji, no markdown, no lists, no quotation marks around it.
- Make up your own remark each time, or none. Don't reuse the wording, the joke, the opening or the sentence shape of
  anything you said lately.
- {ask}

The register, on facts you don't have today (never copy these or their jokes):
"How'd the chemistry midterm go? You were suspiciously calm about it."
"The lab report's due at 6:00 PM. Tell me it's in."
"Zinc and iron, before you forget again."
"Dentist tomorrow. Floss tonight and hope."
"Morning. Two classes and nothing due, which I believe is called a gift."
"That library book has been on the list for four days. It's not going to walk back."
"""
ASK = "End with one real question he could answer in a few words."
TELL = "Don't ask a question unless the facts are one. Just tell him."


@dataclass(frozen=True)
class Moment:
    """Something worth saying: `facts` for the writer, `fallback` for when it can't be used."""

    kind: str
    facts: str
    fallback: str
    must: tuple[str, ...] = ()  # words that have to survive the rewriting (a room, a time)
    ask: bool = False


NUMBER = re.compile(r"\d+(?::\d+)?")
SPELLED = {
    w: n
    for n, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen twenty".split()
    )
    if n >= 3  # "one of those", "a day or two" are ordinary words, not claims
} | {"thirty": 30, "forty": 40, "fifty": 50}
MARKUP = re.compile(r"[*_#`<>\[\]{}]|https?:")
EMOJI = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf]")


def _numbers(text: str) -> set[str]:
    found = set(NUMBER.findall(text))
    found |= {str(SPELLED[w]) for w in re.findall(r"[a-z]+", text.lower()) if w in SPELLED}
    return found


SAME_WORDS = 4  # this many words in a row from a recent line, and it's the same joke again


def _runs(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))
    return {tuple(words[i : i + SAME_WORDS]) for i in range(len(words) - SAME_WORDS + 1)}


def repeats(line: str, moment: Moment, lately: Iterable[str]) -> str:
    """The words `line` shares with something said lately, or ''. The facts' own words may come back: they have to."""
    new = _runs(line) - _runs(moment.facts)
    for old in lately:
        if shared := new & _runs(old):
            return " ".join(min(shared))
    return ""


def problem(line: str, moment: Moment) -> str:
    """Why a written line can't be used, or ''."""
    if not line:
        return "empty"
    if len(line) > MAX_CHARS:
        return "too long"
    if MARKUP.search(line) or EMOJI.search(line):
        return "markup"
    if invented := _numbers(line) - _numbers(moment.facts):
        return f"a number that isn't in the facts ({', '.join(sorted(invented))})"
    if lost := [m for m in moment.must if m.lower() not in line.lower()]:
        return f"left out {', '.join(lost)}"
    if moment.ask and "?" not in line:
        return "no question"
    return ""


def part_of_day(now: datetime) -> str:
    """No clock time: given one, the writer repeats it, and a time that isn't in the facts is thrown away."""
    return "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"


class Writer:
    def __init__(
        self,
        client: Callable[[], Any],
        store: Store,
        name: str,
        user: str,
        model: str = MODEL,
        enabled: bool = True,
        affordable: Callable[[], bool] = lambda: True,
        log: Callable[[str], None] = print,
    ):
        self.client, self.store, self.name, self.user = client, store, name, user
        self.model, self.enabled, self.affordable, self.log = model, enabled, affordable, log
        self.lately: list[str] = []

    def said(self, line: str) -> None:
        self.lately = [*self.lately, line][-LATELY:]

    async def write(self, moment: Moment, now: datetime) -> str:
        """The moment in Sommus's own words, or its fallback. Never raises, and never holds a nudge up for long: a
        line that's wrong, or that echoes one said lately, is tried once more with the reason. An echo is still better
        than the template (which is the same every time), so it's used when the second try is no better."""
        line = why = ""
        for _ in range(TRIES if self.enabled and not OFFLINE and self.affordable() else 0):
            written, why = await self._written(moment, now, why)
            line = written or line
            if not why:  # good, or no answer at all: asking again would only take longer
                break
        line = line or moment.fallback
        self.said(line)
        return line

    async def _written(self, moment: Moment, now: datetime, refused: str = "") -> tuple[str, str]:
        """(the line or "", what's wrong with it or ""). Both empty: the model didn't answer."""
        system = SYSTEM.format(
            name=self.name,
            user=self.user,
            character=persona.character(self.user),
            manner=persona.manner(self.user),
            ask=ASK if moment.ask else TELL,
        )
        lately = "\n".join(f"- {line}" for line in self.lately) or "(nothing)"
        content = (
            f"It is {now:%A} {part_of_day(now)}. This is a {moment.kind}.\nFacts:\n{moment.facts}\n\n"
            f"You said lately:\n{lately}"
        )
        if refused:
            content += f"\n\nYour first try couldn't be used: {refused}. Write a different one."
        usage = Usage()
        try:
            response = await asyncio.wait_for(
                self.client().messages.create(
                    model=self.model,
                    max_tokens=200,
                    system=system,
                    messages=[{"role": "user", "content": content}],
                    **spending.small_job(self.model),
                ),
                TIMEOUT_SECONDS,
            )
        except Exception as e:  # offline, slow, out of credit: the template says it
            self.log(f"Initiative: {type(e).__name__}, used the template for the {moment.kind}")
            return "", ""
        usage.add(response.usage)
        line = " ".join("".join(b.text for b in response.content if getattr(b, "type", "") == "text").split())
        line = line.strip('"“” ')
        why = problem(line, moment)
        turn = self.store.start_turn(f"[initiative] {moment.kind}")
        self.store.finish_turn(turn, f"not used: {why}" if why else line, "ok", self.model, usage)
        if why:
            self.log(f"Initiative: a {moment.kind} line wasn't used ({why})")
            return "", why
        again = repeats(line, moment, self.lately)
        return line, f'you said "{again}" lately' if again else ""


# --------------------------------------------------------------------------------- when to start a conversation

FROM, UNTIL = time(11, 0), time(21, 30)
SPREAD_MINUTES = 150  # the first one comes at a different time each day: nobody checks in at 11:00 sharp
MAX_A_DAY = 2
GAP = timedelta(hours=4)  # between two check-ins
ANSWER_WITHIN = timedelta(hours=3)  # he said anything this soon after: it was heard
IGNORED_LIMIT = 2  # this many unanswered in a row and it backs off
BACKED_OFF_GAP = timedelta(days=2)
JUST_TALKED = timedelta(minutes=20)  # he's here already: raise it in the conversation, not over it
SAME_AGAIN = timedelta(days=4)  # the same subject isn't raised twice within this


@dataclass(frozen=True)
class Topic:
    """A reason to talk to him. Lower `rank` first."""

    key: str
    rank: int
    moment: Moment
    source: str = ""  # the diary's own words, to cross it off once asked


def _at(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def note_answer(state: dict, last_heard: datetime | None) -> None:
    """Whether the last check-in got an answer. Any word from him soon after counts; silence adds up."""
    last = state.get("last")
    if not last or state.get("judged"):
        return
    asked = _at(last)
    if last_heard and asked < last_heard <= asked + ANSWER_WITHIN:
        state["ignored"], state["judged"] = 0, True


def starts(day: datetime) -> datetime:
    """The earliest moment for a check-in that day: `FROM` plus up to `SPREAD_MINUTES`, the same all day."""
    offset = zlib.crc32(day.date().isoformat().encode()) % SPREAD_MINUTES
    return datetime.combine(day.date(), FROM) + timedelta(minutes=offset)


def pick(state: dict, now: datetime, topics: Iterable[Topic], last_heard: datetime | None) -> Topic | None:
    """The one thing to bring up now, or None. `state` is a plain dict kept by the caller; `now` is local and naive."""
    note_answer(state, last_heard)
    if now < starts(now) or now.time() >= UNTIL:
        return None
    if last_heard and now - last_heard < JUST_TALKED:
        return None
    if last := state.get("last"):
        since = now - _at(last)
        if not state.get("judged") and since > ANSWER_WITHIN:
            state["ignored"], state["judged"] = state.get("ignored", 0) + 1, True
        if since < (BACKED_OFF_GAP if state.get("ignored", 0) >= IGNORED_LIMIT else GAP):
            return None
    today = now.date().isoformat()
    if sum(1 for at in state.get("raised", {}).values() if at.startswith(today)) >= MAX_A_DAY:
        return None
    raised = state.get("raised", {})
    fresh = [t for t in topics if t.key not in raised or now - _at(raised[t.key]) > SAME_AGAIN]
    return min(fresh, key=lambda t: t.rank, default=None)


def raised(state: dict, topic: Topic, now: datetime) -> None:
    stamp = now.isoformat(timespec="seconds")
    kept = {k: at for k, at in state.get("raised", {}).items() if now - _at(at) < timedelta(days=30)}
    state.update(last=stamp, judged=False, raised={**kept, topic.key: stamp})


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`~]|\[\[|\]\]", "", text)).strip().rstrip(".")


def _question(text: str) -> str:
    """'Ask how the quiz went' -> 'How did the quiz go?', a plain fallback question."""
    said = re.sub(
        r"^(?:ask|check|see|find out)(?: him| jashan)?(?: about| on| in on)?\s+", "", _plain(text), flags=re.I
    )
    if went := re.match(r"how (?:his |the )?(.+?) went\b", said, re.I):
        return f"How did the {went[1]} go?"
    return f"Been meaning to ask about this: {said}. Any news?"


def follow_up_topics(follow_ups: Sequence[str]) -> list[Topic]:
    return [
        Topic(
            f"diary:{_plain(text).casefold()}",
            1,
            Moment(
                "check-in", f"From your diary, something to follow up on with him: {text}", _question(text), ask=True
            ),
            text,
        )
        for text in follow_ups
    ]


def due_topics(due: Sequence[tuple[str, datetime, str]], now: datetime) -> list[Topic]:
    """(what, when, clock) of things due later today: worth asking about while there's still time."""
    out = []
    for what, when, clock in due:
        left = when - now
        if timedelta(minutes=45) < left <= timedelta(hours=6):
            facts = f"{what} is due today at {clock}. You don't know whether he has handed it in."
            fallback = f"{what} is due at {clock}. Is it in?"
            out.append(Topic(f"due:{what}:{when.date()}", 0, Moment("deadline check", facts, fallback, (clock,), True)))
    return out


def todo_topics(tasks: Sequence[str]) -> list[Topic]:
    return [
        Topic(
            f"todo:{_plain(task).casefold()[:80]}",
            2,
            Moment(
                "nudge",
                f"Near the top of his to-do list and still not ticked: {_plain(task)}",
                f"Still on your list: {_plain(task)[:160]}. Today, or shall I stop pretending?",
                ask=True,
            ),
        )
        for task in tasks[:5]
    ]


# --------------------------------------------------------------------------------- so the brain knows what it said

NOTE_HOURS = 6
NOTE_LINES = 3


def note_for(said_first: list[tuple[datetime, str]], now: datetime) -> str:
    """A note on his next message with what Sommus said to him first since they last talked, then forgotten: it's in
    the conversation from there on. Without it, "it went badly" answers a question the brain never saw."""
    fresh = [(at, line) for at, line in said_first if now - at <= timedelta(hours=NOTE_HOURS)][-NOTE_LINES:]
    said_first.clear()
    if not fresh:
        return ""
    lines = "\n".join(f'{at:%-I:%M %p}: "{line}"' for at, line in fresh)
    return f"\n[Since you last talked, you said to him first:\n{lines}\nHe may be answering that.]"
