"""Fixes from the nightly reviews of 2026-11-26 to 11-28."""

from datetime import datetime

import pytest

from sommus.brain.fastpath import say_battery
from sommus.brain.loop import SUPPLEMENT_QUESTION, project_note


@pytest.mark.parametrize(
    ("path", "free"),
    [
        ("Portfolio/Projects/Sommus — Future Plans.md", True),
        ("Portfolio/Projects/Idea — Smart Glasses.md", True),
        ("Portfolio/Projects/../../Nutrition/Hub.md", False),  # no climbing out
        ("Nutrition/Supplement Log.md", False),
        ("TODO.md", False),
    ],
)
def test_adding_to_a_project_note_needs_no_pin(path, free):
    assert project_note(path) is free


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("Have I logged any of my supplements today?", True),
        ("did I take my creatine", True),
        ("what have I taken today", True),
        ("I took my creatine", False),  # a report, logged by parse_report instead
        ("did I take out the trash", False),
    ],
)
def test_the_supplement_question_is_answered_for_free(text, asks):
    assert bool(SUPPLEMENT_QUESTION.search(text)) is asks


def test_battery_answers_say_which_mac():
    named = "MacBook Pro: 83%, discharging, 12:24 remaining"
    assert say_battery(named) == "Your MacBook Pro is at 83%, about 12 hours left."
    assert say_battery("63%, discharging, 5:08 remaining") == "You're at 63%, about 5 hours left."


def test_a_class_word_is_never_said_twice():
    from sommus import brief
    from sommus.brain import campus

    session = campus.Session("GENE 119", "seminar", datetime(2026, 11, 27, 9, 30), datetime(2026, 11, 27, 10, 20), "")
    assert brief.subject(session, {"GENE 119": "engineering seminar"}) == "engineering seminar"


def test_read_note_finds_the_closest_heading_and_append_verifies(tmp_path, monkeypatch):
    from sommus.nodes.vault import server as vault

    monkeypatch.setattr(vault, "VAULT", tmp_path)
    note = tmp_path / "Portfolio/Projects/Sommus — Future Plans.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Plans\n\n## 7. Feature ideas / backlog\n\n- terminal control\n\n## 8. Done\n\n- lamp\n")
    assert "terminal control" in vault._section("x", note.read_text(), "Feature ideas")
    assert "terminal control" in vault._section("x", note.read_text(), "feature backlog ideas")
    with pytest.raises(Exception, match="No heading"):
        vault._section("x", note.read_text(), "weather")
    said = vault.append_to_note("Portfolio/Projects/Sommus — Future Plans.md", "- room cameras")
    assert "verified" in said and note.read_text().endswith("- room cameras\n")


def test_todays_log_reads_the_days_sommus_log(tmp_path, monkeypatch):
    from sommus.nodes.vault import server as vault

    monkeypatch.setattr(vault, "VAULT", tmp_path)
    (tmp_path / "Sommus Log").mkdir()
    (tmp_path / "Sommus Log/2026-11-28.md").write_text("# Log\n\n- 21:50 asked: battery on my pro\n")
    assert "battery on my pro" in vault.todays_log("2026-11-28")
    assert vault.todays_log("2026-11-01") == "No Sommus log for 2026-11-01 yet."


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("16,000 USD in CAD", "16,000.00 USD is about 22,400.00 CAD (rate 1.4000)."),
        ("what's 50 euros in canadian dollars?", "50.00 EUR is about 70.00 CAD (rate 1.4000)."),
        ("convert 2k usd to cad", "2,000.00 USD is about 2,800.00 CAD (rate 1.4000)."),
    ],
)
def test_currency_conversions_are_free(text, said):
    from sommus.brain import fastpath

    assert fastpath.currency(text, fetch=lambda a, b: 1.4).local() == said


@pytest.mark.parametrize("text", ["how much is a usd worth", "10 usd in usd", "send 20 dollars to Didi"])
def test_currency_leaves_other_requests_alone(text):
    from sommus.brain import fastpath

    assert fastpath.currency(text) is None


def test_battery_on_both_macs_is_free_and_says_each():
    from sommus import devices

    assert devices.without_every_mac("what's the battery on both my Macs") == "what's the battery"
    both = "MacBook Air: 100%, discharging, 11:43 remaining\nMacBook Pro: 56%, discharging, 7:14 remaining"
    assert (
        say_battery(both)
        == "Your MacBook Air is at 100%, about 12 hours left. Your MacBook Pro is at 56%, about 7 hours left."
    )
    assert say_battery("MacBook Air: not reachable right now.") == "MacBook Air isn't reachable right now."


@pytest.mark.parametrize(
    ("text", "app"),
    [("open tiktok", "tiktok"), ("Can you open Spotify for me", "Spotify"), ("launch the instagram app", "instagram")],
)
def test_open_an_app_from_the_iphone_is_free_and_goes_to_the_phone(text, app):
    from sommus.brain.loop import PHONE_OPEN

    assert PHONE_OPEN.match(text)[1] == app


def test_open_from_telegram_is_left_to_the_mac():
    from types import SimpleNamespace

    from sommus.brain.loop import Brain

    brain = SimpleNamespace(source="Telegram")
    assert Brain._phone_open(brain, "open tiktok") is None
    brain.source = "iPhone"
    assert Brain._phone_open(brain, "open tiktok").args == {"app": "tiktok"}
    assert Brain._phone_open(brain, "open my linear algebra notes") is None  # not an app with a link


@pytest.mark.parametrize(
    ("text", "tool", "args"),
    [
        ("Play my gym playlist", "phone_music", {"what": "gym", "control": "play"}),
        ("Can you put on my sleep playlist", "phone_music", {"what": "sleep", "control": "play"}),
        ("Set an alarm for 8:50 AM", "phone_alarm", {"time_24h": "8:50 AM"}),
        ("set an alarm for 7 tomorrow", "phone_alarm", {"time_24h": "7"}),
        ("turn on do not disturb", "phone_focus", {"mode": "Do Not Disturb", "on": True}),
        ("turn off sleep focus", "phone_focus", {"mode": "Sleep", "on": False}),
    ],
)
def test_everyday_phone_commands_are_free_from_the_iphone(text, tool, args):
    from types import SimpleNamespace

    from sommus.brain.loop import Brain

    match = Brain._phone_quick(SimpleNamespace(source="iPhone"), text)
    assert (match.tool, match.args) == (tool, args)
    assert Brain._phone_quick(SimpleNamespace(source="Telegram"), text) is None  # the phone only acts via the Shortcut


@pytest.mark.parametrize("text", ["set an alarm for my meeting", "play the playlist game with me tomorrow and"])
def test_unclear_phone_requests_still_go_to_the_model(text):
    from types import SimpleNamespace

    from sommus.brain.loop import Brain

    assert Brain._phone_quick(SimpleNamespace(source="iPhone"), text) is None
