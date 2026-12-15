"""The sleep and wake phrases are never PIN attempts (bug of 2026-12-15).

The wake phrase holds a PIN word ("override") and digits. Typed into the live window while asleep, the PIN check ran
first: "wrong PIN" twice, then the PIN locked for 5 minutes, and Sommus stayed asleep. These phrases are dummies.
"""

import sqlite3

import pytest
from test_pin import PIN, gated_brain, run

from sommus import sleepmode
from sommus.brain import pin
from sommus.brain.loop import TextDelta
from sommus.interfaces import talk

SLEEP = "dummyrest override 2468"  # test phrases, not anyone's real ones
WAKE = "dummyrise override 2468"


@pytest.fixture(autouse=True)
def phrases(monkeypatch):
    monkeypatch.setenv(sleepmode.PHRASE_ENV["sleep"], SLEEP)
    monkeypatch.setenv(sleepmode.PHRASE_ENV["wake"], WAKE)


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.mark.parametrize("said", [WAKE, SLEEP, "Hey Sommus, " + WAKE, "dummy rise override two four six eight"])
def test_both_phrases_in_either_state_are_recognised_as_phrases(said):
    assert sleepmode.resembles(said)


@pytest.mark.parametrize("said", ["override " + PIN, "my pin is 2468", "dummyrise", "turn on the fan", "2468", ""])
def test_a_pin_or_ordinary_text_is_not_a_phrase(said):
    assert not sleepmode.resembles(said)


def test_the_phrase_never_counts_towards_the_lockout(tmp_path):
    pin.set_pin(tmp_path, PIN)
    gate = pin.Gate(tmp_path, {"peek"}, clock=Clock())
    gate.pending = "read my email"  # a PIN is expected: the worst case
    for _ in range(5):
        assert not gate.claims(WAKE)
        assert gate.attempt(WAKE) is None
        assert gate.attempt(SLEEP) is None
    assert gate.wrong == 0 and gate.locked_out_until == 0.0
    assert gate.attempt("override " + PIN) == "Unlocked for 10 minutes."  # the real PIN still works after


def test_without_phrases_set_the_gate_behaves_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv(sleepmode.PHRASE_ENV["sleep"])
    monkeypatch.delenv(sleepmode.PHRASE_ENV["wake"])
    pin.set_pin(tmp_path, PIN)
    gate = pin.Gate(tmp_path, {"peek"}, clock=Clock())
    assert gate.claims("override 2468") and gate.attempt("override 2468").startswith("Wrong PIN")


async def test_the_wake_phrase_while_awake_reaches_neither_the_pin_nor_the_model_nor_the_log(tmp_path):
    async with gated_brain(tmp_path) as (brain, model, calls):
        events = await run(brain, WAKE)
        said = "".join(e.text for e in events if isinstance(e, TextDelta))
        assert "Nothing changed" in said and "PIN" not in said
        assert model.requests == [] and brain.gate.wrong == 0
        assert WAKE not in str(brain.messages)
        with sqlite3.connect(tmp_path / "test.db") as db:
            logged = [text for (text,) in db.execute("SELECT user_text FROM turns")]
        assert logged == ["[phrase]"]


@pytest.mark.parametrize("expecting", [True, False])
def test_talk_screens_the_phrase_before_the_pin(expecting):
    asleep_phrase = talk.screen(SLEEP, expecting_pin=expecting, is_phrase=lambda t: sleepmode.resembles(t))
    assert asleep_phrase.kind == "sleep"
    # the wake phrase while awake changes nothing: it is dropped, not sent to the PIN check or the model
    assert talk.screen(WAKE, expecting_pin=expecting, is_phrase=lambda t: False).kind == "drop"
    assert talk.screen("five one seven three", expecting_pin=True, is_phrase=lambda t: False).kind == "pin"


def test_the_remote_gate_never_sends_a_phrase_to_the_server():
    from sommus.client import RemoteGate

    posted = []

    class Brain:
        def post_sync(self, route, body):
            posted.append(route)
            return {"answer": "Wrong PIN — I heard 4 digits."}

    gate = RemoteGate(Brain())
    assert gate.attempt(WAKE) is None and not gate.claims(WAKE)
    assert posted == []
