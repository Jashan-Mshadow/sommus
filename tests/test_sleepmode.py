"""Hard sleep: the phrases, the flag file, and that every channel goes quiet until the wake phrase."""

import asyncio
from types import SimpleNamespace

import pytest
from fakes import config
from starlette.testclient import TestClient

from sommus import sleepmode
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy
from sommus.brain.store import Store
from sommus.interfaces import telegram
from sommus.server import Phone, Server
from sommus.sleepmode import Sleep

SLEEP, WAKE = "sleepmax:test-phrase-1", "wakeupmax:test-phrase-1"


@pytest.fixture(autouse=True)
def phrases(monkeypatch):
    monkeypatch.setenv(sleepmode.SLEEP_ENV, sleepmode.digest(SLEEP))
    monkeypatch.setenv(sleepmode.WAKE_ENV, sleepmode.digest(WAKE))


class Everyone:
    def is_mine(self, address: str) -> bool:
        return True


def test_phrases_match_with_or_without_the_name_case_and_spaces():
    stored = sleepmode.digest(SLEEP)
    assert sleepmode.matches("sleepmax:test-phrase-1", stored)
    assert sleepmode.matches("Sommus SLEEPMAX:test-phrase-1", stored)
    assert sleepmode.matches("hey sommus, sleepmax: test-phrase-1.", stored)


def test_near_misses_and_other_text_do_not_match():
    stored = sleepmode.digest(SLEEP)
    for text in ("sleepmax:test-phrase-2", "sleep", "sommus go to sleep", "", "x" * 500, WAKE):
        assert not sleepmode.matches(text, stored)
    assert not sleepmode.matches(SLEEP, "")  # no hash set: nothing matches


def test_the_phrase_matches_however_speech_to_text_writes_it():
    stored = sleepmode.digest("sleepmax:override0517")  # a dummy of the same shape: real phrases never go in the repo
    for heard in (
        "sleepmax:override0517",
        "sleepmax override 0517",
        "Sleep max override 0517.",
        "sleep max, override zero five one seven",
        "Sommus, sleep max override oh five one seven",
        "hey sommus sleepmax override 517",
        "sleepmax override 05 17",
        "uh sleepmax override zero five one seven",
        "Sleep mask override 0517",  # what Gemini wrote for "sleep max" on 2026-11-25
        "sleep Mac's override o five one seven",
        "sleep max overwrite 0517",
    ):
        assert sleepmode.matches(heard, stored), heard


def test_close_but_wrong_spoken_phrases_do_not_match():
    stored = sleepmode.digest("sleepmax:override0517")
    for heard in (
        "sleep max override 0518",
        "sleepmax override",
        "sleep override 0517",
        "wake up max override 0517",
        "please go to sleep now thank you very much sleepmax override 0517",  # too much junk in front
        "I think the override is 0517",
    ):
        assert not sleepmode.matches(heard, stored), heard


def test_the_hash_does_not_contain_the_phrase():
    assert "test-phrase" not in sleepmode.digest(SLEEP)


def test_sleep_then_wake_and_the_state_survives_a_restart(tmp_path):
    sleep = Sleep(tmp_path)
    assert not sleep.asleep
    assert sleep.command("what's the weather") is None
    assert sleep.command(SLEEP, "Telegram") == "sleep"
    assert sleep.asleep
    assert Sleep(tmp_path).asleep  # a new process (a restart, a deploy) finds it still asleep
    assert sleep.command(WAKE) == "wake"
    assert not sleep.asleep and not Sleep(tmp_path).asleep


def test_asleep_only_the_wake_phrase_counts(tmp_path):
    sleep = Sleep(tmp_path)
    sleep.command(SLEEP)
    assert sleep.command(SLEEP) is None  # the sleep phrase again does nothing
    assert sleep.command("hello") is None and sleep.command("sleepmax:wrong") is None
    assert sleep.asleep
    assert sleep.command(WAKE) == "wake"


def test_awake_the_wake_phrase_is_just_text(tmp_path):
    assert Sleep(tmp_path).command(WAKE) is None


def test_with_no_phrases_set_the_feature_is_off(tmp_path, monkeypatch):
    monkeypatch.delenv(sleepmode.SLEEP_ENV)
    assert Sleep(tmp_path).command(SLEEP) is None


def test_the_mac_copies_the_servers_state(tmp_path):
    sleep = Sleep(tmp_path)
    sleep.mirror(True)
    assert sleep.asleep and Sleep(tmp_path).asleep
    sleep.mirror(False)
    assert not sleep.asleep


class FakeBot(telegram.Bot):
    def __init__(self, tmp_path, texts):
        self.allowed, self.offset, self.seen_strangers, self.failures = {42}, None, set(), 0
        self.sleep = Sleep(tmp_path)
        self.brain = SimpleNamespace(gate=SimpleNamespace(active=False))
        self.updates = [
            {"update_id": i, "message": {"message_id": i, "chat": {"id": 42}, "from": {}, "text": text}}
            for i, text in enumerate(texts, 1)
        ]
        self.said, self.deleted, self.reached = [], [], []

    async def poll(self, log=None):
        found, self.updates = self.updates, []
        if not found:
            raise StopAsyncIteration
        return found

    async def say(self, chat, text):
        self.said.append(text)

    async def call(self, method, **params):
        if method == "deleteMessage":
            self.deleted.append(params["message_id"])

    async def handle(self, chat, text, log):
        self.reached.append(text)


async def test_telegram_goes_silent_when_asleep_and_wakes_on_the_phrase(tmp_path):
    bot = FakeBot(tmp_path, ["hi", SLEEP, "are you there?", "wakeupmax:wrong", "/cost", WAKE, "hi again"])
    with pytest.raises(StopAsyncIteration):
        await bot.run(lambda _line: None)
    assert bot.reached == ["hi", "hi again"]  # nothing in between reached the brain
    assert bot.said == ["Going to sleep.", "Awake."]  # the only two words said, one per phrase
    assert bot.deleted == [2, 6]  # both phrases removed from the chat


async def test_the_server_is_silent_while_asleep_and_wakes_on_the_phrase(tmp_path):
    async with NodeHub((), Policy()) as hub:
        sommus = Server(config(tmp_path), hub, Store(tmp_path / "t.db"), Phone(), log=lambda _line: None)
        sommus.tailnet = Everyone()
        told = []

        async def fake_bot_say(chat, text):
            told.append(text)

        sommus.bot = SimpleNamespace(allowed={1}, say=fake_bot_say)
        with TestClient(sommus.app()) as client:
            assert client.get("/health").json()["asleep"] is False
            assert client.post("/ask", json={"text": SLEEP}).json() == {"reply": "Going to sleep.", "action": "sleep"}
            assert sommus.sleep.asleep and client.get("/health").json()["asleep"] is True

            # the iPhone: silent, even for a wrong phrase; the Mac's routes refuse; nudges are dropped
            assert client.post("/ask", json={"text": "turn off the lamp"}).json() == {"reply": "", "action": "sleep"}
            assert client.post("/ask", json={"text": "wakeupmax:nope"}).json() == {"reply": "", "action": "sleep"}
            assert client.post("/live/ask", json={"text": "hi"}).status_code == 423
            assert client.post("/live/tool", json={"name": "x", "args": {}, "asked": "x"}).status_code == 423
            assert client.get("/live/tools").status_code == 200  # the Mac needs it to start while asleep
            await sommus.tell("a nudge")
            assert told == []

            # the Mac's typed line can wake it
            assert client.post("/live/sleep", json={"text": "hello"}).json() == {"changed": None, "asleep": True}
            assert client.post("/live/sleep", json={"text": WAKE}).json() == {"changed": "wake", "asleep": False}
            await sommus.tell("a nudge")
            assert told == ["a nudge"]


async def test_the_scheduler_does_nothing_while_asleep(tmp_path, monkeypatch):
    from sommus import server as server_module

    monkeypatch.setattr(server_module, "TICK_SECONDS", 0)
    async with NodeHub((), Policy()) as hub:
        sommus = Server(config(tmp_path), hub, Store(tmp_path / "t.db"), Phone(), log=lambda _line: None)
        ran = []

        async def tick(now):
            ran.append("tick")

        async def diary(now):
            ran.append("diary")

        sommus.tick, sommus.write_diary = tick, diary
        sommus.sleep.command(SLEEP)
        task = asyncio.create_task(sommus.scheduler())
        await asyncio.sleep(0.05)
        assert ran == []
        sommus.sleep.command(WAKE)
        await asyncio.sleep(0.05)
        task.cancel()
        assert "tick" in ran and "diary" in ran


async def test_a_spoken_phrase_in_a_live_conversation_is_offered_as_it_arrives(tmp_path):
    from test_live import FakeSession, message

    from sommus.brain.loop import Brain
    from sommus.interfaces import live

    offered = []

    async def on_phrase(text):
        offered.append(text)

    async with NodeHub((), Policy()) as hub:
        brain = Brain(config(tmp_path), hub, Store(tmp_path / "t.db"), voice=True)
        player = SimpleNamespace(enqueue=lambda audio: None, flush=lambda: None)
        conv = live.LiveConversation(
            FakeSession(), brain, player, lambda line: None, lambda **k: None, lambda: None, on_phrase=on_phrase
        )
        await conv.handle_message(message(input_transcription=SimpleNamespace(text="sleep max ")))
        await conv.handle_message(message(input_transcription=SimpleNamespace(text="override zero five one seven")))
        await asyncio.sleep(0.05)
    assert offered and offered[-1] == "sleep max override zero five one seven"


def test_garbled_words_still_match_when_the_digits_are_exact(tmp_path, monkeypatch):
    """Speech-to-text wrote an invented word three different ways in one evening (2026-11-25)."""
    monkeypatch.setenv(sleepmode.PHRASE_ENV["sleep"], "sleepmax override 0517")
    monkeypatch.setenv(sleepmode.PHRASE_ENV["wake"], "wakeupmax override 0517")
    sleep = Sleep(tmp_path)
    for heard in ("Sleep mask override 0517", "Leakmax override 0517", "Sommus, sleep Max override 0517.", "sleepmax"):
        sleep.path.unlink(missing_ok=True)
        sleep._seen = (-9.0, False)
        assert (sleep.which(heard) == "sleep") == (heard != "sleepmax"), heard
    assert sleep.which("Sommus. Leakmax override 0517") == "sleep"


def test_wrong_digits_or_other_words_never_match(tmp_path, monkeypatch):
    monkeypatch.setenv(sleepmode.PHRASE_ENV["sleep"], "sleepmax override 0517")
    monkeypatch.setenv(sleepmode.PHRASE_ENV["wake"], "wakeupmax override 0517")
    sleep = Sleep(tmp_path)
    for heard in (
        "sleepmax override 0518",
        "sleepmax override 517 0",
        "go to sleep please",
        "turn off the lamp override 0517",
        "wake up max override 0517",  # the wake phrase while awake is just text, not sleep
        "",
    ):
        assert sleep.which(heard) is None, heard
    assert sleep.last[0] is False  # the empty text left no match behind


def test_only_the_wake_phrase_wakes_even_when_garbled(tmp_path, monkeypatch):
    monkeypatch.setenv(sleepmode.PHRASE_ENV["sleep"], "sleepmax override 0517")
    monkeypatch.setenv(sleepmode.PHRASE_ENV["wake"], "wakeupmax override 0517")
    sleep = Sleep(tmp_path)
    assert sleep.command("sleep mask override 0517") == "sleep"
    assert sleep.command("sleepmax override 0517") is None  # the sleep phrase again, while asleep
    assert sleep.command("wake up Max override 0517") == "wake"
    assert not sleep.asleep


def test_the_near_miss_is_reported_without_its_words(tmp_path, monkeypatch):
    monkeypatch.setenv(sleepmode.PHRASE_ENV["sleep"], "sleepmax override 0517")
    monkeypatch.setenv(sleepmode.PHRASE_ENV["wake"], "wakeupmax override 0517")
    sleep = Sleep(tmp_path)
    assert sleep.which("banana split override 0517") is None
    digits_ok, similarity = sleep.last
    assert digits_ok and similarity < sleepmode.MIN_SIMILARITY


async def test_once_a_day_a_silent_line_says_hard_sleep_is_still_on(tmp_path):
    import json
    from datetime import datetime

    async with NodeHub((), Policy()) as hub:
        sommus = Server(config(tmp_path), hub, Store(tmp_path / "t.db"), Phone(), log=lambda _line: None)
        told = []

        async def fake_bot_say(chat, text, buttons=None, silent=False):
            told.append((text, silent))

        sommus.bot = SimpleNamespace(allowed={1}, say=fake_bot_say)
        sommus.sleep.command(SLEEP)
        flag = json.loads(sommus.sleep.path.read_text())
        sommus.sleep.path.write_text(json.dumps({**flag, "since": "2026-12-06T20:47:00"}))

        await sommus.still_asleep(datetime(2026, 12, 6, 23, 0))  # the night it went to sleep: he knows
        await sommus.still_asleep(datetime(2026, 12, 7, 2, 0))  # night: not before 09:00
        assert told == []
        await sommus.still_asleep(datetime(2026, 12, 15, 9, 5))
        await sommus.still_asleep(datetime(2026, 12, 15, 14, 0))  # once a day
        assert told == [
            ("Still in hard sleep since Dec 6, 20:47 (9 days). Nothing is spoken or sent until you send the wake "
             "phrase.", True)
        ]  # fmt: skip
        assert SLEEP not in told[0][0] and WAKE not in told[0][0]


def test_status_says_since_when_hard_sleep_is_on(tmp_path):
    from datetime import datetime

    from sommus import status

    said = status.report(
        mac_nodes=[], reachable=lambda n: True, asleep=True, requests=0, fast=0, dollars=0.0,
        month_dollars=0.0, cap=10, data_dir=tmp_path, now=datetime(2026, 12, 15, 1, 20),
        asleep_since=datetime(2026, 12, 6, 20, 47),
    )  # fmt: skip
    assert "in hard sleep since Dec 6, 20:47 (9 days)" in said
    assert sleepmode.asleep_for(None, datetime(2026, 12, 15)) == ""
