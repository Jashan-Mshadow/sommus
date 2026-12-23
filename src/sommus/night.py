"""Night: no sound at all on the Mac's speakers while Jashan sleeps.

From `[night] quiet_hours` (default 23:30 to 08:00), or from the moment he says goodnight until the end of that
window. Nudges, reminders, greetings, chimes, lockout messages and hard-sleep confirmations go to Telegram silently
(no buzz on the phone) or wait until morning. An answer to something he asks out loud at night is still spoken,
but short (the live and talk instructions say so). An alarm he set himself (wakeup.py) still rings: that is the
point of it.

This replaces turning quiet mode on by hand each night (it was turned on at 01:15 on Dec 15 after a lockout message
was said out loud). Nothing here calls a model.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from pathlib import Path

DEFAULT_HOURS = ("23:30", "08:00")
FLAG = "night.json"  # "I'm going to sleep" said before the window starts: quiet from then until its end
FORCED: bool | None = None  # tests pin it (tests/conftest.py), so they don't depend on the hour they run at


def clock_time(text: str) -> time:
    hour, minute = (int(x) for x in text.split(":"))
    return time(hour, minute)


def in_quiet_hours(moment: time, start: time, end: time) -> bool:
    """[start, end), and it may wrap past midnight (23:00 → 07:30)."""
    if start == end:
        return False
    if start < end:
        return start <= moment < end
    return moment >= start or moment < end


def _settings(settings: dict | None) -> dict:
    if settings is not None:
        return settings
    from sommus import config

    try:
        return config.section("night")
    except Exception:
        return {}


def hours(settings: dict | None = None) -> tuple[time, time]:
    start, end = _settings(settings).get("quiet_hours", list(DEFAULT_HOURS))
    return clock_time(start), clock_time(end)


def morning_after(now: datetime, settings: dict | None = None) -> datetime:
    """When tonight's quiet ends: the next `end` of the window after `now`."""
    _, end = hours(settings)
    at = now.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def _flag_until(data_dir: Path | None) -> datetime | None:
    if data_dir is None:
        return None
    try:
        return datetime.fromisoformat(json.loads((Path(data_dir) / FLAG).read_text())["until"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def going_to_sleep(data_dir: Path, now: datetime | None = None, settings: dict | None = None) -> datetime:
    """He said goodnight: night starts now, whatever the clock says, and ends at the window's usual end."""
    now = now or datetime.now()
    until = morning_after(now, settings)
    path = Path(data_dir) / FLAG
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"since": now.isoformat(timespec="seconds"), "until": until.isoformat()}))
    return until


def note_quiet(arguments: dict, data_dir: Path | None = None) -> None:
    """`set_quiet` went to the Mac: the server keeps its own note of a goodnight. Its flag file is on the Mac, so
    between "goodnight" and 23:30 the server's own messages still buzzed the phone."""
    folder = data_dir or default_data_dir()
    if arguments.get("on") and arguments.get("until_morning"):
        going_to_sleep(folder)
    elif arguments.get("on") is False:
        (folder / FLAG).unlink(missing_ok=True)


def is_night(now: datetime | None = None, settings: dict | None = None, data_dir: Path | None = None) -> bool:
    """True inside the quiet hours, or after a goodnight until the morning. `[night] enabled = false` turns it off."""
    if FORCED is not None:
        return FORCED
    settings = _settings(settings)
    if not settings.get("enabled", True):
        return False
    now = (now or datetime.now()).replace(tzinfo=None)
    start, end = hours(settings)
    if in_quiet_hours(now.time(), start, end):
        return True
    until = _flag_until(data_dir)
    if until is not None:
        if now < until.replace(tzinfo=None):
            return True
        (Path(data_dir) / FLAG).unlink(missing_ok=True)  # morning: the goodnight is used up
    return False


def default_data_dir() -> Path:
    from sommus import config

    return config.ROOT / "data"


def now_quiet() -> bool:
    """For the Mac's own sounds (chimes, spoken status lines): the window or tonight's goodnight."""
    try:
        return is_night(data_dir=default_data_dir())
    except Exception:
        return False  # a broken config must not make Sommus mute forever, nor crash a chime
