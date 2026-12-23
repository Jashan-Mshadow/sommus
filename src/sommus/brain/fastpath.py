"""Everyday commands answered without the model: $0 and instant.

Not a list of exact sentences — people never say the same thing twice. Each request is
reduced to words; an intent claims it only when *every* remaining word belongs to that
intent's vocabulary. "lower brightness by 12%", "make the screen a bit dimmer" and
"brightness down 12" all land on one intent, while "set brightness to 20 and open Spotify"
("and open spotify" left over) or "why is my battery draining" ("why draining") go to the
model. A false match does the wrong thing; a missed one only costs what it did before,
so the rule leans hard towards missing.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

# Words that carry no intent of their own.
FILLER = {
    "please", "pls", "can", "could", "would", "will", "you", "u", "the", "my", "a", "an", "it", "its",
    "sommus", "somis", "sommis", "hey", "yo", "ok", "okay", "just", "set", "turn", "make", "put", "change", "get",
    "give", "tell", "me", "to", "at", "by", "percent", "so", "is", "whats", "what", "of", "level", "current",
    "currently", "now", "right", "laptop", "mac", "macbook", "computer", "for", "be", "how", "much",
    "bit", "little", "slightly", "lot", "some", "abit", "thanks", "thank", "up", "down",
}  # fmt: skip
# Direction words that fit either level. The ones below them belong to one level only: "brighter" is
# never about sound, and "louder" never about the screen. (Shared lists sent "make it brighter" to the volume.)
UP = {"up", "increase", "raise", "higher", "boost", "more"}
DOWN = {"down", "decrease", "lower", "reduce", "less"}
LOUD_UP, LOUD_DOWN = {"louder", "loud"}, {"quieter", "softer", "quiet"}
BRIGHT_UP, BRIGHT_DOWN = {"brighter", "bright"}, {"dim", "dimmer", "darker", "dark"}
SOUND_WORDS = {"volume", "sound", "audio"} | LOUD_UP | LOUD_DOWN
SCREEN_WORDS = {"brightness"} | BRIGHT_UP | BRIGHT_DOWN
PLAIN_ADJECTIVES = {"loud", "quiet", "bright", "dark"}  # "how loud is it": a question, not a direction
MAX = {"max", "maximum", "full"}
MIN = {"min", "minimum", "zero"}
STEP_SMALL, STEP_DEFAULT, STEP_BIG = 5, 10, 25
WEATHER_TRIGGERS = {"weather", "temperature", "temp", "rain", "raining", "forecast", "cold", "hot", "warm", "snow",
                    "snowing", "umbrella"}  # fmt: skip

VOCAB = {
    "battery": {"battery", "charge", "charged", "charging", "percentage", "left", "life", "remaining", "low", "do",
                "i", "have", "got", "still"},
    "time": {"time", "clock"},
    "date": {"date", "day", "today", "todays"},
    "brightness": SCREEN_WORDS | {"screen", "display", "too"} | UP | DOWN | MAX | MIN,
    "volume": SOUND_WORDS | {"too"} | UP | DOWN | MAX | MIN,
    "list_apps": {"apps", "app", "applications", "programs", "open", "running", "do", "i", "have", "are", "which"},
    "clipboard": {"clipboard", "on", "in", "do", "i", "have", "whats", "read", "show", "contents", "copied"},
    "audio_output": {"which", "bluetooth", "audio", "sound", "output", "device", "connected", "to", "check", "am", "i",
                     "playing", "through", "using", "speaker", "speakers", "headphones", "what", "is", "are", "on",
                     "airpods", "earbuds", "buds", "coming", "going", "from", "out", "where"},
    "messages": {"do", "i", "have", "any", "unread", "new", "messages", "message", "texts", "imessages", "imessage",
                 "in", "the", "app", "check", "read", "my", "are", "there", "whats", "what", "on", "of"},
    "now_playing": {"playing", "song", "track", "this", "music", "listening", "called", "name", "which", "am", "i",
                    "spotify", "on"},
    "wifi": {"wifi", "wi", "fi", "network", "internet", "connected", "on", "am", "i", "which", "whats", "using", "do",
             "have", "got", "there", "working", "down"},
    "shortcuts": {"shortcuts", "do", "i", "have", "list", "show", "which", "available", "are", "there", "any"},
    "mute": {"mute", "sound", "audio", "volume"},
    "unmute": {"unmute", "sound", "audio", "volume"},
    "play_pause": {"pause", "play", "resume", "stop", "music", "song", "spotify", "playback", "playing"},
    "next": {"skip", "next", "song", "track", "this"},
    "previous": {"previous", "back", "go", "last", "song", "track"},
    "lock": {"lock", "screen"},
    # The SwitchBot plug (home node, on the server): the lamp at home now, the fan before. "plug" alone works too.
    "fan": {"fan", "plug", "lamp", "light", "lights", "on", "off", "switch", "kill", "start", "stop", "room",
            "bedroom", "desk", "is", "are", "whats", "what", "running", "status", "check", "back", "again"},
    "flashlight": {"flashlight", "torch", "on", "off", "phone", "phones", "iphone", "light", "switch", "kill"},
    "screen_off": {"off", "screen", "display", "sleep", "monitor"},
    "weather": WEATHER_TRIGGERS
    | {"outside", "today", "tomorrow", "degrees", "like", "going", "need", "i", "do", "an", "does", "feel"},

    "calendar": {"class", "classes", "lecture", "lectures", "lab", "labs", "tutorial", "tutorials", "calendar",
                 "schedule", "events", "event", "plans", "planned", "busy", "free", "on", "do", "i", "have", "are",
                 "am", "today", "tomorrow", "todays", "tomorrows", "tonight", "next", "this", "week", "weekend",
                 "morning", "afternoon", "evening", "when", "where", "rooms", "room", "with", "anything", "any",
                 "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "first", "last",
                 "left", "else", "going", "got", "does", "start", "end", "in", "looking", "look", "like"},
    # Class questions answered from the schedule file by brain/campus.py, no model and no calendar call.
    "campus": {"class", "classes", "lecture", "lectures", "lab", "labs", "tutorial", "tutorials", "next", "today",
               "tomorrow", "todays", "tomorrows", "where", "when", "do", "i", "have", "are", "am", "any", "anything",
               "more", "left", "rest", "else", "first", "start", "starts", "room", "in", "on", "this", "day", "got",
               "does", "going", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"},
    "due": {"due", "deadline", "deadlines", "assignment", "assignments", "homework", "anything", "any", "coming",
            "soon", "next", "this", "week", "today", "tomorrow", "do", "i", "have", "got", "are", "monday", "tuesday",
            "wednesday", "thursday", "friday", "saturday", "sunday", "days", "seven", "7", "on"},
    "holiday": {"holiday", "holidays", "next", "upcoming", "coming", "stat", "statutory", "long", "weekend", "day",
                "off", "when", "does", "fall", "on", "this", "year", "are", "there", "any"},
}  # fmt: skip

# "I'm done": the conversation ends and the device stops listening (the Mac's voice modes, the iPhone's Action
# Button). Whole sentences only, so "turn off the flashlight" is still a request.
DISMISS = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|alright|cool|sommus|oh|yeah|yep|hey|um+|uh+|perfect|great|nice|no)[\s,]+)*"
    r"(?:that'?s (?:all|it)|that'?ll be all|thanks?(?: you)?|never ?mind|(?:go to )?sleep|stop listening|"
    r"good ?bye|bye|good ?night|nothing|no thanks|i'?m good|all good|we'?re done|done|"
    r"(?:you can )?turn off|(?:you'?re|your|ur) good(?: to go)?|you can go|that'?s enough)"
    r"(?:[\s,]+(?:sommus|thanks?(?: you)?))*\W*$",
    re.I,
)

# Words that make a sentence more than one simple command.
STOP_WORDS = {"and", "then", "also", "after", "before", "if", "when", "why", "dont", "not", "never", "no", "or"}
# Said after the place ("time in Delhi right now"), so not part of its name.
AFTER_PLACE = {"right", "now", "rn", "today", "tomorrow", "currently", "please", "pls", "tonight", "outside"}


@dataclass(frozen=True)
class Match:
    intent: str
    tool: str | None = None  # tool to run; None for answers computed right here
    args: dict[str, Any] = field(default_factory=dict)
    read_tool: str | None = None  # for relative changes: read the current level first
    delta: int = 0
    local: Callable[[], str] | None = field(default=None, compare=False)
    phrase: Callable[[str], str] | None = field(default=None, compare=False)
    fallback: str | None = None  # the tool to use when `tool` isn't connected (e.g. no server: the Mac's Reminders)
    fallback_args: dict[str, Any] | None = None  # its arguments, when they differ


def words(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("where's", "where is").replace("when's", "when is")
    text = text.replace("what's", "whats").replace("it's", "its").replace("don't", "dont")
    text = re.sub(r"(\w)'s\b", r"\1", text)  # "screen's too dim", "didi's number"
    return re.findall(r"[a-z]+|\d{1,4}", text)


QUESTION_STARTS = {"is", "are", "whats", "what", "which", "am", "do", "does", "how", "where", "check"}


def _reads_status(tokens: list[str]) -> bool:
    """'turn on wifi' shares every word with 'is the wifi on': only a question, or a request with no on/off, reads."""
    return "on" not in tokens or tokens[0] in QUESTION_STARTS


def _number(tokens: list[str]) -> int | None:
    numbers = [int(t) for t in tokens if t.isdigit()]
    return numbers[0] if len(numbers) == 1 else None


def _claims(intent: str, tokens: list[str]) -> bool:
    content = [t for t in tokens if not t.isdigit() and t not in FILLER]
    return bool(content) and all(t in VOCAB[intent] for t in content)


def _level_change(intent: str, tokens: list[str], raw: str) -> Match | None:
    """brightness/volume: absolute ("to 40"), relative ("by 12", "a bit"), or just read it."""
    if intent == "brightness":
        set_tool, read_tool = "set_brightness", "get_brightness"
    else:
        set_tool, read_tool = "set_volume", "get_volume"
    number = _number(tokens)
    if number is not None and number > 100:
        return None
    going_up = any(t in UP | LOUD_UP | BRIGHT_UP for t in tokens)
    going_down = any(t in DOWN | LOUD_DOWN | BRIGHT_DOWN for t in tokens)
    if tokens[:1] and tokens[0] in QUESTION_STARTS and "too" not in tokens:
        # "how loud is it" asks; it must not turn the sound up. A question with a real direction ("is it louder
        # now") is left to the model.
        directions = (UP | DOWN | LOUD_UP | LOUD_DOWN | BRIGHT_UP | BRIGHT_DOWN) - PLAIN_ADJECTIVES
        if number is not None or any(t in directions for t in tokens):
            return None
        return Match(intent, read_tool)
    if "too" in tokens:  # "too dim" wants it brighter, "too loud" wants it quieter
        too = set(tokens)
        going_up = bool(too & {"dim", "dark", "darker", "quiet", "quieter", "soft", "softer", "low"})
        going_down = bool(too & {"bright", "brighter", "loud", "louder", "high"})
        if going_up == going_down:
            return None
    if going_up and going_down:
        return None
    if any(t in MAX for t in tokens):
        return Match(intent, set_tool, {"level": 100})
    if any(t in MIN for t in tokens):
        return Match(intent, set_tool, {"level": 0})
    relative = re.search(r"\bby\s+\d", raw) or ((going_up or going_down) and not re.search(r"\b(to|at)\s+\d", raw))
    if relative:
        if not (going_up or going_down):
            return None  # "brightness by 12" — which way?
        if number is not None:
            step = number
        elif "slightly" in tokens:
            step = STEP_SMALL
        elif "lot" in tokens:
            step = STEP_BIG
        else:
            step = STEP_DEFAULT
        return Match(intent, set_tool, read_tool=read_tool, delta=step if going_up else -step)
    if number is not None:
        return Match(intent, set_tool, {"level": number})
    return Match(intent, read_tool)  # "what's the volume"


def split_place(tokens: list[str]) -> tuple[list[str], str | None]:
    """'what time is it in new delhi right now' -> (['what', 'time', 'is', 'it', 'right', 'now'], 'new delhi')"""
    if "in" not in tokens:
        return tokens, None
    at = len(tokens) - 1 - tokens[::-1].index("in")
    after = tokens[at + 1 :]
    place = [t for t in after if t not in AFTER_PLACE and t not in {"the"}]
    if not place or len(place) > 3 or any(t.isdigit() for t in place):
        return tokens, None
    return tokens[:at] + [t for t in after if t in AFTER_PLACE], " ".join(place)


def match(
    text: str,
    weather: Callable[[list[str]], str] | None = None,
    places: Callable[[str], Any] | None = None,
    campus: Callable[[str, list[str]], str] | None = None,
    apps: Callable[[], dict[str, str]] | None = None,
    follow: str | None = None,
    todo: Callable[[list[str]], str] | None = None,
    now: datetime | None = None,
) -> Match | None:
    """`follow` is "volume" or "brightness" when one was just changed, so "a bit more" continues it, or "plug"
    when the plug was just switched, so "turn it back on" does."""
    raw = " ".join(text.strip().lower().split())
    tokens = words(raw)
    present = set(tokens)
    # "when is Diwali" is a question, not "when X happens, do Y" — only a holiday intent can claim it.
    stopped = present & STOP_WORDS - ({"when"} if tokens[:1] == ["when"] else set())
    # "what's on my to-do list for the rest of today and tomorrow" is long and has an "and" (between two days only).
    asks_todo = bool(todo) and len(tokens) <= 16 and _asks_for_todo(tokens)
    if not tokens or (len(tokens) > 12 or stopped) and not asks_todo:
        return None
    if asks_todo:
        return Match("todo", local=lambda: todo(tokens))
    later = _PLUG_LATER.search(raw)  # "turn off the lamp in 5 minutes": a plug timer on the server
    if later and (found := _plug_later(words(raw[: later.start()]), later, follow, now or datetime.now())):
        return found

    if found := reminder(text):
        return found
    if found := _tab_command(tokens):
        return found
    if apps and (found := _app_command(tokens, apps)):
        return found
    if (
        _claims("list_apps", tokens)
        and present & {"apps", "app", "applications", "programs"}
        and (present & {"open", "running"})
    ):
        return Match("list_apps", "list_apps")
    if (
        _claims("audio_output", tokens)
        and (
            present
            & {
                "bluetooth",
                "audio",
                "output",
                "device",
                "speaker",
                "speakers",
                "headphones",
                "airpods",
                "earbuds",
                "buds",
            }
            or ("sound" in present and present & {"coming", "going"})
        )
        and present & {"connected", "playing", "through", "using", "device", "output", "which", "coming", "going"}
    ):
        return Match("audio_output", "get_audio_output", phrase=say_audio_output)
    if (
        _claims("messages", tokens)
        and present & {"messages", "texts", "imessages", "imessage", "message"}
        and present & {"unread", "new"}
    ):
        return Match("messages", "read_messages", {"limit": 10}, phrase=lambda result: result)
    if _claims("clipboard", tokens) and "clipboard" in present:
        return Match("clipboard", "get_clipboard")
    if _claims("wifi", tokens) and present & {"wifi", "wi", "network", "internet"} and _reads_status(tokens):
        return Match("wifi", "get_wifi")
    if _claims("shortcuts", tokens) and "shortcuts" in present:
        return Match("shortcuts", "list_shortcuts")
    if _claims("screen_off", tokens) and present & {"off", "sleep"} and present & {"screen", "display", "monitor"}:
        return Match("screen_off", "sleep_display", phrase=lambda _: "Screen's off.")
    switch = present & {"on", "off", "kill"} and tokens[0] not in {"is", "are", "whats", "what"}  # not "is it on?"
    if found := _plug_command(tokens, follow):
        return found
    if _claims("flashlight", tokens) and present & {"flashlight", "torch"} and switch:
        on = "on" in present and not present & {"off", "kill"}
        return Match("flashlight", "phone_flashlight", {"on": on}, phrase=lambda result: result)
    if _claims("lock", tokens) and "lock" in present:
        return Match("lock", "lock_screen", phrase=lambda _: "Locked.")
    if _claims("unmute", tokens) and "unmute" in present:
        return Match("unmute", "set_mute", {"muted": False}, phrase=lambda _: "Sound's back on.")
    if _claims("mute", tokens) and "mute" in present:
        return Match("mute", "set_mute", {"muted": True}, phrase=lambda _: "Muted.")
    if _claims("next", tokens) and present & {"skip", "next"}:
        return Match("next", "media_control", {"action": "next"}, phrase=lambda _: "Skipped.")
    if _claims("previous", tokens) and present & {"previous", "back", "last"}:
        return Match("previous", "media_control", {"action": "previous"}, phrase=lambda _: "Going back.")
    if _claims("play_pause", tokens) and present & {"pause", "play", "resume", "stop"}:
        # Said, "pause" means pause: a toggle started the music when it was already paused.
        wants = "pause" if present & {"pause", "stop"} else "play"
        if present & {"pause", "stop"} and present & {"play", "resume"}:
            wants = "play_pause"
        return Match("play_pause", "media_control", {"action": wants})
    if _claims("now_playing", tokens) and (
        "playing" in present or ("song" in present and present & {"this", "name", "called"})
    ):
        return Match("now_playing", "get_now_playing")
    if _claims("battery", tokens) and "battery" in present:
        return Match("battery", "get_battery", phrase=say_battery)
    if _claims("time", tokens) and "time" in present:
        return Match("time", local=lambda: f"It's {datetime.now():%-I:%M %p}.")
    rest, place = split_place(tokens)
    if place and places:
        if _claims("time", rest) and "time" in rest:
            return Match("time_in", local=lambda: time_in(places(place)))
        if weather and _claims("weather", rest) and set(rest) & WEATHER_TRIGGERS:
            return Match("weather_in", local=lambda: weather(rest, places(place)))
    classy = present & {"class", "classes", "lecture", "lectures", "lab", "labs", "tutorial", "tutorials"}
    if campus and classy and _claims("campus", tokens):
        return Match("campus", local=lambda: campus("classes", tokens))
    if campus and present & {"due", "deadline", "deadlines"} and _claims("due", tokens):
        return Match("due", local=lambda: campus("due", tokens))
    if (
        _claims("calendar", tokens)
        and present & {"class", "classes", "lecture", "lectures", "lab", "labs", "tutorial", "tutorials", "calendar",
                       "schedule", "events", "plans", "busy", "free"}
        and not (present & {"holiday", "holidays"})
    ):  # fmt: skip
        # The server reads the Google calendars itself (calendars.py, $0, <1 s); without it, Claude Code on the
        # Mac reads them. Nothing for the model to add on either side.
        from sommus.calendars import asked_range

        start, days = asked_range(tokens, date.today())
        return Match(
            "calendar",
            "calendar_events",
            {"start": start, "days": days},
            phrase=lambda result: result,
            fallback="ask_claude",
            fallback_args={"task": text.strip()},
        )
    if _claims("holiday", tokens) and present & {"holiday", "holidays"} and present & {"next", "upcoming", "coming"}:
        return Match("holiday", local=next_holidays)
    if tokens[:2] == ["when", "is"] and (name := " ".join(t for t in tokens[2:] if t not in FILLER)):
        if holiday_named(name):
            return Match("holiday", local=lambda: when_is(name))
    if _claims("date", tokens) and present & {"date", "day"}:
        return Match("date", local=lambda: f"It's {datetime.now():%A, %B %-d}.")
    level = _level_intent(tokens, follow)
    if level and _claims(level, tokens) or level and not [t for t in tokens if t not in FILLER]:
        found = _level_change(level, tokens, raw)
        if found:
            return found
    if weather and _claims("weather", tokens) and present & WEATHER_TRIGGERS:
        return Match("weather", local=lambda: weather(tokens, None))
    return None


def _level_intent(tokens: list[str], follow: str | None) -> str | None:
    """Which level a request is about: its own words decide ("louder", "dim"); words that fit both
    ("a bit more", "turn it up") follow whichever was changed a moment ago, and go to the model otherwise."""
    present = set(tokens)
    sound, screen = bool(present & SOUND_WORDS), bool(present & SCREEN_WORDS)
    if sound and screen:
        return None
    if sound:
        return "volume"
    if screen or ("too" in present and present & {"screen", "display"}):
        return "brightness"
    if follow in ("volume", "brightness") and present & (UP | DOWN | MAX | MIN):
        return follow
    if "turn" in present and present & {"up", "down"}:
        return "volume"  # "turn it up" with nothing changed lately: on a Mac that means the sound
    return None


# ---------------------------------------------------------------- the plug (lamp)
PLUG_NOUNS = {"fan", "plug", "lamp", "light", "lights"}
PLUG_QUESTIONS = {"is", "are", "whats", "what", "check"}
# Words speech-to-text puts around a plug command ("I'm at my lamp turn my lamp on"). They carry no meaning, but the
# all-words-must-belong rule sent that one to Sonnet ($0.057, 2026-11-23). Switching only, and only with a plug noun.
PLUG_EXTRA = {
    "i", "im", "m", "am", "ll", "ve", "d", "s", "t", "go", "ahead", "also", "need", "want", "like", "and", "then",
    "really", "quick", "quickly", "real", "yeah", "yes", "um", "uh", "here", "there", "home", "dark", "when", "while",
    "because", "since", "ready", "again",
}  # fmt: skip


def _claims_plug(tokens: list[str]) -> bool:
    content = [t for t in tokens if not t.isdigit() and t not in FILLER]
    return bool(content) and all(t in VOCAB["fan"] or t in PLUG_EXTRA for t in content)


def _plug_name(present: set[str]) -> str:
    """The name passed to plug_*: matched against the SwitchBot app's names, and one plug answers to any."""
    if present & {"lamp", "light", "lights"}:
        return "lamp"
    return "fan" if "fan" in present else ""


def _plug_switch(tokens: list[str], follow: str | None) -> tuple[bool, str] | None:
    """(on?, plug name) for "turn off the lamp", "lamp on", or "turn it back on" right after a plug command."""
    present = set(tokens)
    named = present & PLUG_NOUNS
    if not _claims_plug(tokens) or not (named or follow == "plug"):
        return None
    if not named and not present & {"on", "off"}:
        return None  # "start" or "stop" alone after the lamp could mean the music
    if tokens[0] in PLUG_QUESTIONS:
        return None
    on = bool(present & {"on", "start"}) and not present & {"off", "kill", "stop"}
    off = bool(present & {"off", "kill", "stop"}) and not present & {"on", "start"}
    if on == off:
        return None
    return on, _plug_name(present)


def _plug_command(tokens: list[str], follow: str | None) -> Match | None:
    present = set(tokens)
    if (
        _claims("fan", tokens)
        and present & PLUG_NOUNS
        and (tokens[0] in PLUG_QUESTIONS or present & {"status", "running"})
    ):
        if not present & {"start", "stop", "kill", "switch", "on", "off"} or tokens[0] in PLUG_QUESTIONS:
            return Match("fan", "plug_status", {"plug": _plug_name(present)}, fallback="ble_plug_status",
                         fallback_args={})  # fmt: skip
    if not (switched := _plug_switch(tokens, follow)):
        return None
    on, name = switched
    noun = (name or "plug").capitalize()
    # The cloud first; if it can't reach the plug (no Wi-Fi, e.g. eduroam), the Mac's Bluetooth (loop.py `fallback`).
    return Match("fan", "plug_on" if on else "plug_off", {"plug": name},
                 phrase=lambda _, on=on: f"{noun}'s {'on' if on else 'off'}.",
                 fallback="ble_plug_on" if on else "ble_plug_off", fallback_args={})  # fmt: skip


def _plug_later(tokens: list[str], when: re.Match[str], follow: str | None, now: datetime) -> Match | None:
    """'turn off the lamp in 5 minutes', 'lamp on at 7 am': schedule_plug on the server, which switches it then."""
    if not (switched := _plug_switch(tokens, follow)):
        return None
    due = _due(when, now)
    if isinstance(due, datetime) and when["h"] and not when["ap"] and not (when["day"] or when["day2"]):
        # No AM/PM: whichever is next. Reminders read "at 1" as 1 PM; "lamp off at 1:30" after midnight is 1:30 AM.
        hour, minute = int(when["h"]) % 12, int(when["m"] or 0)
        times = [now.replace(hour=h, minute=minute, second=0, microsecond=0) + timedelta(days=d)
                 for d in (0, 1) for h in (hour, hour + 12)]  # fmt: skip
        due = min((t for t in times if t > now), default=due)
    if not isinstance(due, datetime) or due <= now or due - now > timedelta(days=2):
        return None
    on, name = switched
    noun = (name or "plug").capitalize()
    due = (due + timedelta(seconds=30)).replace(second=0, microsecond=0)  # to the nearest minute
    state = "on" if on else "off"
    if when["n"]:
        said = f"{noun} goes {state} in {_say_span(due - now)}."
    else:
        said = f"{noun} goes {state} {say_when(due, now)}."
    return Match("fan", "schedule_plug", {"on": on, "due": f"{due:%Y-%m-%d %H:%M}", "plug": name},
                 phrase=lambda _: said)  # fmt: skip


def _say_span(span: timedelta) -> str:
    minutes = max(1, round(span.total_seconds() / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' * (minutes != 1)}"
    hours = minutes / 60
    return f"{hours:g} hour{'s' * (hours != 1)}" if hours == int(hours) or minutes % 30 == 0 else f"{minutes} minutes"


# ---------------------------------------------------------------- reminders and timers
# "remind me to X at 8", "remind me tomorrow at 9 to X", "set a timer for 10 minutes". The task is free text,
# so the every-word rule can't apply; instead the whole sentence has to fit a template, with an explicit
# "to" before the task ("remind me what my next class is" is a question, not a reminder). Both become a
# Reminders entry, which outlives Sommus and rings on the iPhone too.
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15,
        "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "half": 0.5}  # fmt: skip
_COUNT = r"\d{1,3}|half an?|a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|forty|fifty|sixty"
_UNIT = r"min(?:ute)?s?|hours?|hrs?"
_IN = rf"in\s+(?P<n>{_COUNT})\s+(?P<unit>{_UNIT})"
_AT = (
    r"(?:(?P<day>today|tonight|tomorrow)\s+)?(?:at\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?"
    r"(?:\s+(?P<day2>today|tonight|tomorrow))?"
)
_WHEN = rf"(?:{_IN}|{_AT}|(?P<only>tonight|tomorrow))"
_LEAD = r"^(?:(?:hey|yo|ok|okay)\s+)?(?:sommus|somis|sommis)?[,\s]*(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
_REMIND_A = re.compile(_LEAD + rf"remind\s+me\s+to\s+(?P<task>.+?)(?:\s+(?:at\s+)?{_WHEN})?[.!?\s]*$", re.I)
_REMIND_B = re.compile(_LEAD + rf"remind\s+me\s+{_WHEN}\s+to\s+(?P<task>.+?)[.!?\s]*$", re.I)
_REMIND_C = re.compile(_LEAD + rf"remind\s+me\s+(?:again\s+)?{_WHEN}[.!?\s]*$", re.I)  # no task: "remind me at 11:15"
# The end of a plug command that says when: "... in 5 minutes", "... at 1 am", "... tomorrow at 7".
_PLUG_LATER = re.compile(rf"\s+(?:{_IN}|(?=(?:today|tonight|tomorrow)?\s*at\s){_AT})[.!?\s]*$", re.I)
_TIMER = re.compile(
    _LEAD + rf"(?:set\s+(?:a\s+|me\s+a\s+)?)?(?:(?P<n1>\d{{1,3}})[\s-]+(?P<u1>{_UNIT})\s+timer"
    rf"|timer\s+(?:for\s+)?(?P<n2>{_COUNT})\s+(?P<u2>{_UNIT}))(?:\s+please)?[.!?\s]*$",
    re.I,
)
_DAY_WORDS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "weekend", "week", "month",
              "morning", "afternoon", "evening", "noon", "midnight", "tonight", "tomorrow", "today"}  # fmt: skip
_TASK_STOP = {"and", "then", "also", "if", "when", "unless", "or", "every", "each", "daily", "weekly"}


def _minutes(n: str, unit: str) -> float | None:
    n = n.lower().split()[0]
    value = float(n) if n.isdigit() else _NUM.get(n)
    if not value:
        return None
    return value * 60 if unit.lower().startswith("h") else value


def _clock_time(hour: int, minute: int, ap: str | None, day: str | None, now: datetime) -> datetime | None:
    """'at 8' means the next 8 o'clock still ahead: 8 PM in the afternoon, 8 AM tomorrow late at night.
    'tonight' means PM; 'tomorrow at 9' means 9 AM. 1-6 without AM/PM is always the afternoon: nobody
    asks for 3 AM by saying "at 3"."""
    if not (0 <= minute < 60) or hour > 23 or (ap and not 1 <= hour <= 12):
        return None
    if ap:
        hour = hour % 12 + (12 if ap.lower().startswith("p") else 0)
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if not ap and 1 <= hour <= 6:
        hour += 12
    if day == "tomorrow":
        return base + timedelta(days=1, hours=hour, minutes=minute)
    if day == "tonight" and not ap and hour < 12:
        hour += 12
    for h in (hour, hour + 12) if not ap and hour < 12 and day != "tonight" else (hour,):
        when = base + timedelta(hours=h, minutes=minute)
        if when > now:
            return when
    if day in ("today", "tonight"):
        return None  # "today at 8" when 8 PM is gone: ask the model, don't guess
    return base + timedelta(days=1, hours=hour, minutes=minute)


def _due(m: re.Match[str], now: datetime) -> datetime | None | bool:
    """The time a reminder is for; None = no time said; False = said but couldn't be read."""
    groups = m.groupdict()
    if groups.get("n"):
        minutes = _minutes(groups["n"], groups["unit"])
        return now + timedelta(minutes=minutes) if minutes else False
    if groups.get("h"):
        day = groups.get("day") or groups.get("day2")
        return _clock_time(int(groups["h"]), int(groups.get("m") or 0), groups.get("ap"), day, now) or False
    if only := groups.get("only"):
        return (
            now.replace(hour=20, minute=0, second=0, microsecond=0) + timedelta(days=only == "tomorrow")
            if only == "tonight"
            else now.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
        )
    return None


def say_when(when: datetime, now: datetime) -> str:
    clock = f"{when:%-I:%M %p}".replace(":00 ", " ")
    if when.date() == now.date():
        return f"at {clock}"
    if when.date() == now.date() + timedelta(days=1):
        return f"tomorrow at {clock}"
    return f"{when:%A} at {clock}"


def reminder(text: str, now: datetime | None = None) -> Match | None:
    now = now or datetime.now()
    raw = " ".join(text.strip().split())
    if m := _TIMER.match(raw):
        n, unit = (m["n1"], m["u1"]) if m["n1"] else (m["n2"], m["u2"])
        minutes = _minutes(n, unit)
        if not minutes or minutes > 24 * 60:
            return None
        when = now + timedelta(minutes=minutes)
        label = f"{int(minutes)} min" if minutes < 60 else f"{minutes / 60:g} hr"
        return Match(
            "timer",
            "set_reminder",
            {"title": f"Timer ({label})", "due": f"{when:%Y-%m-%d %H:%M}"},
            phrase=lambda _: f"Timer set for {label}, it ends {say_when(when, now)}.",
            fallback="create_reminder",
        )
    m = _REMIND_B.match(raw) or _REMIND_A.match(raw) or _REMIND_C.match(raw)
    if not m:
        return None
    task = (m.groupdict().get("task") or "Reminder").strip(" ,.")
    task_words = set(words(task))
    if not task or len(task) > 120 or task_words & _TASK_STOP or task_words <= {"me", "it", "this", "that"}:
        return None
    if re.search(r"\b(?:in|at|by|on)\s*$|\b(?:at|by|before|after|around)\s+\d", task, re.I) or task_words & _DAY_WORDS:
        return None  # a time we couldn't read ended up in the task ("at 8ish", "on friday at 3")
    due = _due(m, now)
    if due is False:
        return None
    task = task[0].upper() + task[1:]
    args: dict[str, Any] = {"title": task}
    if due:
        args["due"] = f"{due:%Y-%m-%d %H:%M}"
    said = f"Done, I'll remind you {say_when(due, now)}." if due else "It's on your reminders."
    return Match("reminder", "set_reminder", args, phrase=lambda _: said, fallback="create_reminder")


TODO_WORDS = {"todo", "todos", "to", "do", "list", "tasks", "task", "whats", "what", "on", "my", "have", "i",
              "left", "next", "need", "read", "out", "the", "is", "are", "top", "of", "remaining", "for", "today",
              "tomorrow", "tonight", "this", "week", "rest"}  # fmt: skip
DAY_WORDS = {"today", "tomorrow", "tonight"}


def _asks_for_todo(tokens: list[str]) -> bool:
    """'what's on my to-do list', 'what do I have to do', 'read my todos' — not 'add X to my to-do list'.
    An "and" is fine only between two days ("the rest of today and tomorrow")."""
    tokens = [
        t
        for i, t in enumerate(tokens)
        if not (t == "and" and 0 < i < len(tokens) - 1 and tokens[i - 1] in DAY_WORDS and tokens[i + 1] in DAY_WORDS)
    ]
    named = {"todo", "todos", "tasks"} & set(tokens) or "to do" in " ".join(tokens)
    return bool(named) and all(t in TODO_WORDS or t in FILLER for t in tokens)


def say_tasks(tasks: list[str], added: list[str] | None = None, shown: int = 5) -> str:
    def plain(items: list[str]) -> str:
        # Markdown and emoji (⏭️, ☐) read aloud as noise.
        items = [re.sub(r"(?<=\w)_(?=\w)", " ", t) for t in items]  # phone_timer: "phone timer"
        return "; ".join(re.sub(r"[*_~`]|[^\w\s,.;:'\"()&/+–—-]", "", t).strip() for t in items)

    added = added or []
    if not tasks and not added:
        return "Your to-do list is clear."
    more = len(tasks) - shown
    said = f"Top of your list: {plain(tasks[:shown])}." if tasks else ""
    said += f" And {more} more after that." if more > 0 else ""
    if added:
        said += f" You also added: {plain(added[:shown])}."
    return said.strip()


OPEN_VERBS = {"open", "launch", "start"}
QUIT_VERBS = {"quit", "close", "kill"}
APP_FILLER = {"app", "the", "my", "up", "application"}


def _app_command(tokens: list[str], apps: Callable[[], dict[str, str]]) -> Match | None:
    """'open spotify' / 'quit messages' / 'can you launch the calculator app' — only when what's
    left after the verb is exactly an installed app's name. 'open my LEARN page' goes to the model."""
    lead = 0
    while lead < len(tokens) and tokens[lead] in FILLER and tokens[lead] not in OPEN_VERBS | QUIT_VERBS:
        lead += 1
    if lead >= len(tokens) or tokens[lead] not in OPEN_VERBS | QUIT_VERBS:
        return None
    rest = [t for t in tokens[lead + 1 :] if t not in APP_FILLER and t not in {"please", "pls", "for", "me"}]
    if not rest:
        return None
    name = apps().get(" ".join(rest))
    if not name:
        return None
    if tokens[lead] in OPEN_VERBS:
        return Match("open_app", "open_app", {"name": name}, phrase=lambda _: f"Opening {name}.")
    return Match("quit_app", "quit_app", {"name": name})


# ---------------------------------------------------------------- Chrome tabs
# "close this tab", "close the YouTube tab", "close all my YouTube tabs", "switch to my Gmail tab". The site's name is
# the one open slot, like an app's name above: at most three plain words, none of them filler or a word that makes
# it some other request ("a new tab", "the next tab", "the other tabs"). Anything more goes to the model.
TAB_CLOSE = {"close", "shut"}
TAB_FOCUS = {"switch", "go", "jump", "head", "open", "show", "bring", "focus"}
TAB_LEAD = {"over", "back", "to", "me", "up", "on"}  # "switch over to", "go back to", "show me", "bring up"
TAB_ALL = {"all", "every"}
TAB_THIS = {"this", "that", "current"}
TAB_TAIL = {"please", "pls", "now", "for", "me"}
TAB_NOT_A_NAME = {
    "new", "another", "blank", "empty", "incognito", "private", "next", "previous", "last", "other", "others",
    "first", "second", "third", "old", "recent", "same", "these", "those", "them", "some", "few", "both", "two",
    "three", "four", "five", "back", "each", "any", "extra", "duplicate", "duplicates", "open", "opened", "in",
    "with", "from", "except", "but", "tab", "tabs", "window", "windows", "browser", "of", "on", "this", "that",
}  # fmt: skip


def _tab_command(tokens: list[str]) -> Match | None:
    lead = 0
    while lead < len(tokens) and tokens[lead] in FILLER and tokens[lead] not in TAB_CLOSE | TAB_FOCUS:
        lead += 1
    if lead >= len(tokens) or tokens[lead] not in TAB_CLOSE | TAB_FOCUS:
        return None
    verb, rest = tokens[lead], tokens[lead + 1 :]
    while rest and rest[-1] in TAB_TAIL:
        rest = rest[:-1]
    if not rest or rest[-1] not in {"tab", "tabs"}:
        return None
    plural, body = rest[-1] == "tabs", rest[:-1]
    if verb in TAB_FOCUS:
        while body and body[0] in TAB_LEAD:
            body = body[1:]
    every = False
    while body and body[0] in TAB_ALL | {"the", "my", "of"}:
        every = every or body[0] in TAB_ALL
        body = body[1:]
    this = bool(body) and body[0] in TAB_THIS
    body = body[1:] if this else body
    if body == ["chrome"]:
        body = []  # "close the chrome tab": the one in front
    if len(body) > 3 or any(not t.isalpha() or t in FILLER or t in TAB_NOT_A_NAME for t in body):
        return None
    name = " ".join(body)
    if verb in TAB_FOCUS:
        if not name or plural or every or this:
            return None
        return Match("tab_focus", "focus_browser_tab", {"tab": name}, phrase=lambda _: f"Switched to {name.title()}.")
    if not name:
        if plural or every:
            return None  # "close all tabs": too much to do without the model
        return Match("tab_close", "close_browser_tabs", {"tabs": ["current"]}, phrase=lambda _: "Tab closed.")
    many = plural or every
    return Match(
        "tab_close",
        "close_browser_tabs",
        {"tabs": [name], "all_matching": many},
        phrase=lambda result: say_closed(result, name),
    )


def say_closed(result: str, name: str) -> str:
    """'Closed 3 tabs: ...' -> 'Closed 3 Youtube tabs.' The titles aren't read out."""
    found = re.match(r"Closed (\d+) tab", result)
    count = int(found.group(1)) if found else 1
    return f"Closed the {name.title()} tab." if count == 1 else f"Closed {count} {name.title()} tabs."


def app_key(name: str) -> str:
    return " ".join(words(name))


APP_DIRS = ("/Applications", "/System/Applications", "/System/Applications/Utilities", "~/Applications")


@functools.lru_cache(maxsize=1)
def _scan_apps(bucket: int) -> dict[str, str]:
    from pathlib import Path

    found: dict[str, str] = {}
    for folder in APP_DIRS:
        root = Path(folder).expanduser()
        if not root.is_dir():
            continue
        for app in root.glob("*.app"):
            name = app.stem
            found.setdefault(app_key(name), name)
            parts = app_key(name).split()
            if len(parts) > 1 and parts[0] in {"google", "microsoft", "adobe", "visual"}:
                found.setdefault(" ".join(parts[1:]), name)  # "chrome" -> Google Chrome, "word" -> Microsoft Word
    return found


def installed_apps() -> dict[str, str]:
    """Spoken name -> real app name, from the Applications folders. Rescanned every 10 minutes."""
    import time

    return _scan_apps(int(time.time() // 600))


# ---------------------------------------------------------------- replies that sound like a person


def say_audio_output(raw: str) -> str:
    """'Logi Z207 (speakers)' -> 'Sound is going to the Logi Z207, a speaker.'"""
    found = re.match(r"(.*) \((headphones|speakers)\)\s*$", raw.strip())
    if not found:
        return raw
    kind = "headphones" if found[2] == "headphones" else "a speaker"
    return f"Sound is going to {found[1]}, {kind}."


def say_battery(raw: str) -> str:
    """'63%, discharging, 5:08 remaining, on Battery Power' -> "You're at 63%, about 5 hours left." """
    if "\n" in raw.strip():  # both Macs: one line each
        return " ".join(say_battery(line) for line in raw.strip().splitlines() if line.strip())
    if raw.strip().endswith("not reachable right now."):
        return raw.strip().replace(": not reachable right now.", " isn't reachable right now.")
    percent = re.search(r"(\d+)%", raw)
    if not percent:
        return raw
    named = re.match(r"(MacBook (?:Air|Pro)|Mac mini|Mac Studio|iMac): ", raw)
    level = f"Your {named.group(1)} is at {percent.group(1)}%" if named else f"You're at {percent.group(1)}%"
    if "discharging" not in raw and "charging" in raw:
        return f"{level} and charging."
    if "charged" in raw:
        return f"{level}, fully charged."
    left = re.search(r"(\d+):(\d{2}) remaining", raw)
    if not left:
        return f"{level}."
    hours, minutes = int(left.group(1)), int(left.group(2))
    if hours == 0:
        return f"{level}, about {minutes} minutes left."
    rounded = hours + (1 if minutes >= 30 else 0)
    return f"{level}, about {rounded} hour{'s' if rounded != 1 else ''} left."


def say_level(intent: str, level: int) -> str:
    return f"{'Brightness' if intent == 'brightness' else 'Volume'} is at {level}."


def level_from(raw: str) -> int | None:
    found = re.search(r"(\d{1,3})%", raw)
    return int(found.group(1)) if found else None


# ---------------------------------------------------------------- weather, from a free API

WEATHER_WORDS = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
    51: "drizzling", 53: "drizzling", 55: "drizzling", 61: "light rain", 63: "raining", 65: "heavy rain",
    71: "light snow", 73: "snowing", 75: "heavy snow", 80: "showers", 81: "showers", 82: "heavy showers",
    95: "thunderstorms", 96: "thunderstorms", 99: "thunderstorms",
}  # fmt: skip


def weather_answer(tokens: list[str], place: str, latitude: float, longitude: float) -> str:
    """Open-Meteo: free, no key. Replaces a ~2.7¢ web search for one of the most common questions."""
    import httpx2

    response = httpx2.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "timezone": "auto",
            "forecast_days": 2,
            "current": "temperature_2m,apparent_temperature,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        },
        timeout=8,
    )
    response.raise_for_status()
    data = response.json()
    daily = data["daily"]
    wants_rain = bool({"rain", "raining", "umbrella"} & set(tokens))

    if "tomorrow" in tokens:
        high, low = round(daily["temperature_2m_max"][1]), round(daily["temperature_2m_min"][1])
        rain = daily["precipitation_probability_max"][1]
        sky = WEATHER_WORDS.get(daily["weather_code"][1], "mixed skies")
        if wants_rain:
            return f"Tomorrow there's a {rain}% chance of rain in {place}, with a high of {high}."
        return f"Tomorrow in {place}: {sky}, high of {high}, low of {low}, {rain}% chance of rain."

    now = data["current"]
    temp, feels = round(now["temperature_2m"]), round(now["apparent_temperature"])
    sky = WEATHER_WORDS.get(now["weather_code"], "")
    high, rain = round(daily["temperature_2m_max"][0]), daily["precipitation_probability_max"][0]
    if wants_rain:
        return f"There's a {rain}% chance of rain today. Right now it's {temp} degrees and {sky}."
    feels_part = f", feels like {feels}" if abs(feels - temp) >= 3 else ""
    return f"It's {temp} degrees and {sky} in {place}{feels_part}. High of {high} today, {rain}% chance of rain."


# ---------------------------------------------------------------- anywhere in the world


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    timezone: str
    country_code: str = ""
    is_country: bool = False


# Countries where one clock would be wrong; answered with a city on each side.
SPREAD_OUT = {
    "US": [("New York", "America/New_York"), ("Los Angeles", "America/Los_Angeles")],
    "CA": [("Toronto", "America/Toronto"), ("Vancouver", "America/Vancouver")],
    "AU": [("Sydney", "Australia/Sydney"), ("Perth", "Australia/Perth")],
    "BR": [("São Paulo", "America/Sao_Paulo"), ("Manaus", "America/Manaus")],
    "RU": [("Moscow", "Europe/Moscow"), ("Vladivostok", "Asia/Vladivostok")],
    "MX": [("Mexico City", "America/Mexico_City"), ("Tijuana", "America/Tijuana")],
}
ALIASES = {
    "usa": "United States", "us": "United States", "america": "United States", "the us": "United States",
    "uk": "United Kingdom", "england": "United Kingdom", "britain": "United Kingdom", "uae": "United Arab Emirates",
    "punjab": "Amritsar", "delhi": "New Delhi", "nyc": "New York", "la": "Los Angeles", "sf": "San Francisco",
}  # fmt: skip
SAID_AS = {"punjab": "Punjab"}  # looked up through a city, but answered with the name that was asked


@functools.lru_cache(maxsize=256)
def find_place(name: str) -> Place:
    """Any city or country, from Open-Meteo's free geocoder. Raises if it isn't a real, sizeable place,
    so the request goes to the model rather than answering for a village that happens to share a word."""
    import httpx2

    response = httpx2.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": ALIASES.get(name, name), "count": 5, "language": "en"},
        timeout=6,
    )
    response.raise_for_status()
    for found in response.json().get("results", []):
        is_country = found.get("feature_code", "").startswith("PCL")
        if is_country or (found.get("population") or 0) >= 20_000:
            if not found.get("timezone") and found.get("country_code") not in SPREAD_OUT:
                continue
            return Place(
                SAID_AS.get(name, found["name"]),
                found["latitude"],
                found["longitude"],
                found.get("timezone", ""),
                found.get("country_code", ""),
                is_country,
            )
    raise LookupError(f"no sizeable place called {name!r}")


def _clock(zone: str, now: datetime) -> str:
    there = now.astimezone(ZoneInfo(zone))
    day = f" {there:%A}" if there.date() != now.date() else ""
    return f"{there:%-I:%M %p}{day}"


def _gap(zone: str, now: datetime) -> str:
    offset = now.astimezone(ZoneInfo(zone)).utcoffset() - now.utcoffset()
    hours = offset.total_seconds() / 3600
    if hours == 0:
        return "the same time as here"
    whole, part = int(abs(hours)), abs(hours) % 1
    amount = f"{whole}" + {0.5: " and a half", 0.25: " and a quarter", 0.75: " and three quarters"}.get(part, "")
    unit = "hour" if abs(hours) == 1 else "hours"
    return f"{amount} {unit} {'ahead' if hours > 0 else 'behind'}"


def time_in(place: Place, now: datetime | None = None) -> str:
    # An aware `now` keeps its own zone: .astimezone() would convert it to the machine's zone, which
    # is UTC on a server and made "how far ahead" wrong everywhere but this laptop.
    now = now if now and now.tzinfo else (now or datetime.now()).astimezone()
    if place.is_country and place.country_code in SPREAD_OUT:
        (a, zone_a), (b, zone_b) = SPREAD_OUT[place.country_code]
        return f"It's {_clock(zone_a, now)} in {a} and {_clock(zone_b, now)} in {b}."
    return f"It's {_clock(place.timezone, now)} in {place.name}, {_gap(place.timezone, now)}."


# ---------------------------------------------------------------- holidays: Ontario, plus Indian festivals


def _holidays(start: date) -> list[tuple[date, str]]:
    import holidays

    years = [start.year, start.year + 1]
    ontario = holidays.Canada(subdiv="ON", years=years)
    india = holidays.India(years=years, categories=("public", "optional"))
    found: dict[tuple[date, str], None] = {}
    for calendar, suffix in ((ontario, ""), (india, " (India)")):
        for day, names in calendar.items():
            for name in names.split("; "):
                if day >= start and "(estimated)" not in name:
                    found[(day, name.replace(" (observed)", "") + suffix)] = None
    return sorted(found)


def _say_day(day: date, today: date) -> str:
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return f"{day:%A, %B %-d}" + (f", {day.year}" if day.year != today.year else "")


def next_holidays(today: date | None = None) -> str:
    today = today or date.today()
    ontario = [(d, n) for d, n in _holidays(today) if not n.endswith("(India)")]
    (day, name), (day2, name2) = ontario[0], ontario[1]
    return (
        f"The next Ontario holiday is {name}, {_say_day(day, today)}. After that, {name2} on {_say_day(day2, today)}."
    )


def _holiday_words(name: str) -> set[str]:
    return set(words(name)) - {"day", "s", "india", "the", "of", "jayanti", "observed"}


def holiday_named(query: str, today: date | None = None) -> tuple[date, str] | None:
    """'diwali' -> (2026-11-08, 'Diwali (Deepavali) (India)'). Every query word must be in the name."""
    wanted = set(words(query)) - {"day", "s", "the"}
    if not wanted:
        return None
    for day, name in _holidays(today or date.today()):
        if wanted <= _holiday_words(name):
            return day, name
    return None


def when_is(query: str, today: date | None = None) -> str:
    today = today or date.today()
    found = holiday_named(query, today)
    if not found:
        raise LookupError(query)
    day, name = found
    return f"{name.replace(' (India)', '')} is {_say_day(day, today)}."


# "16,000 USD in CAD" cost $0.077 on Sonnet (2026-11-26). Free ECB rates from Frankfurter instead; any failure falls
# through to the model.
CURRENCIES = {
    "usd": "USD", "dollars": "USD", "us dollars": "USD", "cad": "CAD", "canadian dollars": "CAD", "eur": "EUR",
    "euros": "EUR", "euro": "EUR", "gbp": "GBP", "pounds": "GBP", "inr": "INR", "rupees": "INR", "jpy": "JPY",
    "yen": "JPY", "aud": "AUD", "cny": "CNY", "yuan": "CNY", "mxn": "MXN", "chf": "CHF",
}  # fmt: skip
_CUR = "|".join(sorted((re.escape(c) for c in CURRENCIES), key=len, reverse=True))
CURRENCY = re.compile(
    rf"^\s*(?:what(?:'s| is)\s+|how much is\s+|convert\s+)?[$€£₹]?\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?\s*({_CUR})\s+"
    rf"(?:in|to|into)\s+({_CUR})\s*\??\s*$",
    re.IGNORECASE,
)


def currency(text: str, fetch=None) -> Match | None:
    found = CURRENCY.match(text)
    if not found:
        return None
    amount = float(found[1].replace(",", "")) * (1000 if found[2] else 1)
    source, target = CURRENCIES[found[3].lower()], CURRENCIES[found[4].lower()]
    if source == target:
        return None

    def convert() -> str:
        rate = (fetch or _rate)(source, target)
        return f"{amount:,.2f} {source} is about {amount * rate:,.2f} {target} (rate {rate:.4f})."

    return Match("currency", local=convert)


def _rate(source: str, target: str) -> float:
    import httpx2

    reply = httpx2.get(f"https://api.frankfurter.dev/v1/latest?base={source}&symbols={target}", timeout=5)
    reply.raise_for_status()
    return float(reply.json()["rates"][target])
