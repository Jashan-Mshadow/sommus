"""The context-only stress guess (stress.py): opt-in, off by default, never from one sentence alone."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fakes import FakeModel, config, text_reply

from sommus import stress
from sommus.brain.loop import Brain
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy
from sommus.brain.store import Store

NOW = datetime(2026, 12, 16, 15, 0)


@pytest.mark.parametrize("said", ["I'm cooked", "honestly i'm so stressed", "I haven't slept", "too much to do"])
def test_his_words(said):
    assert stress.his_words([said])


@pytest.mark.parametrize("said", ["cook dinner", "the steak is cooked", "stress test the server", "I slept well"])
def test_ordinary_words_are_not_stress(said):
    assert not stress.his_words([said])


def test_late_nights_count_by_the_night_they_started():
    times = [datetime(2026, 12, 16, 2, 10), datetime(2026, 12, 15, 3, 0), datetime(2026, 12, 15, 23, 50)]
    assert stress.late_nights(times, NOW) == [date(2026, 12, 14), date(2026, 12, 15)]


def test_one_sentence_alone_is_not_enough_but_words_plus_context_are():
    alone = stress.score(exams=[], late=[], open_tasks=3, words=["I'm cooked"])
    together = stress.score(exams=["ECE 105 exam Fri Dec 18, 9:00"], late=[], open_tasks=3, words=["I'm cooked"])
    assert not alone.high and together.high
    assert together.score > alone.score + 0.35  # the bonus for both


def test_context_alone_can_be_high():
    s = stress.score(exams=["ECE 105 exam Fri"], late=[date(2026, 12, 14), date(2026, 12, 15)], open_tasks=20, words=[])
    assert s.high and "up past 1 AM 2 of the last 3 nights" in s.why() and "20 open tasks" in s.why()


def test_the_note_is_concrete_and_points_to_help_without_a_score():
    s = stress.score(exams=["ECE 105 exam Fri Dec 18, 9:00"], late=[], open_tasks=0, words=["I'm cooked"])
    note = stress.request_note(s)
    assert "ECE 105 exam" in note and "no therapy-speak" in note and "Counselling" in note
    assert str(s.score) not in note
    assert stress.request_note(stress.Stress(0.2)) == ""


def test_exams_come_from_sessions_and_deadlines():
    session = SimpleNamespace(kind="EXAM", course="ECE 105", start=NOW + timedelta(days=2))
    deadline = SimpleNamespace(what="MATH 115 final", due=NOW + timedelta(days=1))
    schedule = SimpleNamespace(upcoming=lambda now, days: [session], due_within=lambda now, days: [deadline])
    assert stress.exams_soon(schedule, NOW) == ["ECE 105 exam Fri Dec 18, 15:00", "MATH 115 final Thu Dec 17"]


async def test_off_by_default_and_on_it_reaches_the_request_once(tmp_path, monkeypatch):
    from sommus.brain import campus

    cfg = replace(config(tmp_path))
    async with NodeHub((), Policy()) as hub:
        model = FakeModel(text_reply("ok"), text_reply("ok"), text_reply("ok"))
        brain = Brain(cfg, hub, Store(tmp_path / "t.db"), client=model)
        assert not brain.stress.enabled  # the default
        [e async for e in brain.handle("I'm cooked", None)]
        assert "likely stressed" not in str(model.requests[-1]["messages"][-1])

        brain.stress = stress.Tracker({"enabled": True})
        session = SimpleNamespace(kind="EXAM", course="ECE 105", start=datetime.now() + timedelta(days=1))
        fake = SimpleNamespace(upcoming=lambda now, days: [session], due_within=lambda now, days: [])
        monkeypatch.setattr(campus, "schedule_path", lambda: tmp_path / "schedule.toml")
        (tmp_path / "schedule.toml").write_text("")
        monkeypatch.setattr(campus, "cached", lambda path: fake)
        [e async for e in brain.handle("honestly I'm cooked", None)]
        assert "likely stressed" in str(model.requests[-1]["messages"][-1])
        [e async for e in brain.handle("I'm so stressed", None)]
        assert "likely stressed" not in str(model.requests[-1]["messages"][-1])  # once per 90 minutes
