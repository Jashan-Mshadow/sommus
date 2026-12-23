"""Night: no sound at all on the Mac while he sleeps (sommus/night.py). Nothing here plays sound."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from mcp import Client

from sommus import herald, night, scenes
from sommus.interfaces import live, talk, voice
from sommus.nodes.laptop import macos, speak

HOURS = {"quiet_hours": ["23:30", "08:00"]}


@pytest.fixture
def clock_decides(monkeypatch):
    monkeypatch.setattr(night, "FORCED", None)


@pytest.mark.parametrize(
    ("at", "quiet"),
    [("23:29", False), ("23:30", True), ("01:15", True), ("07:59", True), ("08:00", False), ("14:00", False)],
)
def test_the_window_wraps_past_midnight(clock_decides, at, quiet):
    hour, minute = map(int, at.split(":"))
    assert night.is_night(datetime(2026, 12, 15, hour, minute), HOURS) is quiet


def test_goodnight_starts_it_early_and_the_morning_ends_it(clock_decides, tmp_path):
    evening = datetime(2026, 12, 14, 22, 10)
    assert not night.is_night(evening, HOURS, tmp_path)
    until = night.going_to_sleep(tmp_path, evening, HOURS)
    assert until == datetime(2026, 12, 15, 8, 0)
    assert night.is_night(datetime(2026, 12, 14, 22, 11), HOURS, tmp_path)
    assert not night.is_night(datetime(2026, 12, 15, 8, 1), HOURS, tmp_path)
    assert not (tmp_path / night.FLAG).exists()  # used up: tomorrow evening is loud again


def test_it_can_be_turned_off(clock_decides):
    assert not night.is_night(datetime(2026, 12, 15, 2, 0), {**HOURS, "enabled": False})


@pytest.fixture
def announcer(tmp_path, monkeypatch):
    a = speak.Announcer(tmp_path / "quiet")
    a._settings = {}
    spoken = []
    monkeypatch.setattr(a, "_speak", spoken.append)
    monkeypatch.setattr(speak, "announcer", a)
    monkeypatch.setattr(macos, "volume", lambda: macos.VolumeState(50, False))
    a.spoken = spoken
    return a


async def test_at_night_announce_refuses_except_for_an_alarm_he_set(announcer, monkeypatch):
    from sommus.nodes.laptop.server import server

    monkeypatch.setattr(night, "FORCED", True)
    async with Client(server) as client:
        nudge = await client.call_tool("announce", {"text": "Physics in fifteen."})
        alarm = await client.call_tool("announce", {"text": "Time to get up.", "alarm": True})
    assert nudge.is_error and "night" in nudge.content[0].text
    assert not alarm.is_error and announcer.spoken == ["Time to get up."]


async def test_goodnight_sets_night_quiet_until_morning_not_quiet_mode_forever(announcer, monkeypatch, tmp_path):
    from sommus.nodes.laptop.server import server

    monkeypatch.setattr(night, "default_data_dir", lambda: tmp_path)
    async with Client(server) as client:
        said = await client.call_tool("set_quiet", {"on": True, "until_morning": True})
    assert "Night quiet until" in said.content[0].text
    assert (tmp_path / night.FLAG).exists() and not announcer.quiet()


def test_no_chime_at_night(monkeypatch):
    played = []
    monkeypatch.setattr(voice.subprocess, "Popen", lambda *a, **k: played.append(a))
    monkeypatch.setattr(night, "FORCED", True)
    voice.chime(voice.CHIME_WAKE)
    monkeypatch.setattr(night, "FORCED", False)
    voice.chime(voice.CHIME_WAKE)
    assert len(played) == 1


def test_the_herald_keeps_nudges_off_the_speakers_at_night(monkeypatch):
    hub = SimpleNamespace(reachable=lambda name: True)
    h = herald.Herald(hub, tell=None, settings={"quiet_hours": ["23:00", "07:30"]}, log=lambda _l: None)
    monkeypatch.setattr(night, "FORCED", True)
    assert not h.can_speak(datetime(2026, 12, 15, 14, 0))  # goodnight said early: night by the flag, not the clock


def test_at_night_live_and_talk_answer_in_one_short_soft_sentence(clock_decides):
    late = live.instructions("Sommus", "Jashan", now=datetime(2026, 12, 15, 1, 15))
    day = live.instructions("Sommus", "Jashan", now=datetime(2026, 12, 15, 14, 0))
    assert "It's night" in late and "It's night" not in day


def test_talk_says_only_a_working_pin_out_loud_at_night():
    assert talk.unlocked_reply("Unlocked for 10 minutes.")
    assert not talk.unlocked_reply("Too many wrong tries. Try again in 5 minutes.")
    assert not talk.unlocked_reply("Going dark, sir.")


@pytest.mark.parametrize("said", ["I'm going to sleep", "going to sleep", "I'm going to bed", "good night"])
def test_going_to_sleep_runs_the_goodnight_scene(said):
    from sommus import config

    book = scenes.load(config.section("scenes"))
    found = scenes.fast_match(said, book)
    assert found is not None and found.args == {"name": "goodnight"}


async def test_telegram_is_silent_at_night(tmp_path, monkeypatch):
    from fakes import config as test_config

    from sommus.brain.nodes import NodeHub
    from sommus.brain.permissions import Policy
    from sommus.brain.store import Store
    from sommus.server import Phone, Server

    async with NodeHub((), Policy()) as hub:
        sommus = Server(test_config(tmp_path), hub, Store(tmp_path / "t.db"), Phone(), log=lambda _line: None)
        sent = []

        async def say(chat, text, buttons=None, silent=False):
            sent.append(silent)

        sommus.bot = SimpleNamespace(allowed={1}, say=say)
        monkeypatch.setattr(night, "FORCED", True)
        await sommus.tell("A reminder.")
        monkeypatch.setattr(night, "FORCED", False)
        await sommus.tell("A reminder.")
    assert sent == [True, False]


def test_a_goodnight_said_early_reaches_the_server_too(clock_decides, tmp_path, monkeypatch):
    """The flag file is written on the Mac: from "goodnight" to 23:30 the server's messages still buzzed the phone."""
    monkeypatch.setattr(night, "default_data_dir", lambda: tmp_path)
    night.note_quiet({"on": True})  # plain quiet mode isn't night
    assert not (tmp_path / night.FLAG).exists()
    night.note_quiet({"on": True, "until_morning": True})
    assert night.now_quiet()
    night.note_quiet({"on": False})
    assert not (tmp_path / night.FLAG).exists()


async def test_the_hub_notes_a_goodnight_even_with_the_mac_asleep(clock_decides, tmp_path, monkeypatch):
    from sommus.brain.nodes import NodeHub

    monkeypatch.setattr(night, "default_data_dir", lambda: tmp_path)

    class Asleep:
        async def connected(self):
            return None

    hub = NodeHub.__new__(NodeHub)
    assert await hub._call_remote(Asleep(), "set_quiet", {"on": True, "until_morning": True}) is None
    assert (tmp_path / night.FLAG).exists()
