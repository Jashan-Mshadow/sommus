"""Sommus speaking first (sommus/initiative.py), one character everywhere, and not answering the room.
Nothing here calls a model or plays sound."""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fakes import FakeModel

from sommus import initiative, persona
from sommus.brain import budget, diary
from sommus.brain.store import Store, Usage
from sommus.initiative import Moment, Topic
from sommus.interfaces import live

NOON = datetime(2026, 12, 22, 14, 0)


def said(text):
    usage = SimpleNamespace(input_tokens=900, output_tokens=30)
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=usage, stop_reason="end_turn")


@pytest.fixture
def writer(monkeypatch, tmp_path):
    monkeypatch.setattr(initiative, "OFFLINE", False)

    def make(*responses, **kw):
        model = FakeModel(*responses)
        store = Store(tmp_path / "s.db")
        return initiative.Writer(lambda: model, store, "Sommus", "Jashan", log=lambda _l: None, **kw), model, store

    return make


CLASS = Moment("evening heads-up", "The physics quiz is due tomorrow at 5:00 PM.", "TEMPLATE", ("5:00 PM",))


async def test_a_nudge_is_said_in_its_own_words(writer):
    w, model, store = writer(said("Physics quiz closes 5:00 PM tomorrow, sir. Future you sends his regards."))
    assert await w.write(CLASS, NOON) == "Physics quiz closes 5:00 PM tomorrow, sir. Future you sends his regards."
    request = model.requests[0]
    assert request["model"] == "claude-haiku-5-5" and request["thinking"] == {"type": "disabled"}
    assert "Alfred" in request["system"]
    assert 0 < store.cost_month() < 0.001  # counted, and next to nothing


@pytest.mark.parametrize(
    "bad",
    [
        "Physics quiz at 4:00 PM tomorrow.",  # a time that isn't in the facts
        "Quiz closes 5:00 PM tomorrow, in three parts.",  # a made-up number, spelled out
        "Physics quiz tomorrow.",  # lost the time
        "**Quiz** 5:00 PM tomorrow.",
        "",
        "5:00 PM " + "very " * 80 + "soon.",
    ],
)
async def test_anything_wrong_falls_back_to_the_template(writer, bad):
    w, _, _ = writer(said(bad))
    assert await w.write(CLASS, NOON) == "TEMPLATE"


async def test_an_error_or_a_slow_model_never_loses_the_nudge(writer, monkeypatch):
    w, _, _ = writer(RuntimeError("offline"))
    assert await w.write(CLASS, NOON) == "TEMPLATE"
    monkeypatch.setattr(initiative, "TIMEOUT_SECONDS", 0.01)

    async def slow(**_):
        await asyncio.sleep(1)

    w.client = lambda: SimpleNamespace(messages=SimpleNamespace(create=slow))
    assert await w.write(CLASS, NOON) == "TEMPLATE"


async def test_no_money_no_call_and_it_knows_what_it_said_lately(writer):
    w, model, _ = writer(said("First, 5:00 PM."), said("Second, 5:00 PM."))
    await w.write(CLASS, NOON)
    await w.write(CLASS, NOON)
    assert "First, 5:00 PM." in model.requests[1]["messages"][0]["content"]
    w.affordable = lambda: False
    assert await w.write(CLASS, NOON) == "TEMPLATE" and len(model.requests) == 2


def topic(key="diary:quiz", rank=1):
    return Topic(key, rank, Moment("check-in", "f", "How was it?", ask=True))


def test_it_starts_a_conversation_at_a_decent_time_and_not_twice():
    state = {}
    assert initiative.pick(state, NOON.replace(hour=9), [topic()], None) is None
    assert initiative.pick(state, NOON.replace(hour=22), [topic()], None) is None
    assert initiative.pick(state, NOON, [topic()], NOON - timedelta(minutes=5)) is None  # they're talking already
    first = initiative.pick(state, NOON, [topic("todo:x", 2), topic()], None)
    assert first.key == "diary:quiz"
    initiative.raised(state, first, NOON)
    assert initiative.pick(state, NOON + timedelta(hours=1), [topic("todo:x", 2)], None) is None  # too soon
    assert initiative.pick(state, NOON + timedelta(hours=5), [topic()], NOON + timedelta(minutes=9)) is None  # same one
    assert initiative.pick(state, NOON + timedelta(hours=5), [topic("todo:x", 2)], None).key == "todo:x"


def test_it_backs_off_when_he_does_not_answer_and_comes_back_when_he_does():
    state = {}
    for i in range(2):
        now = NOON + timedelta(days=i)
        initiative.raised(state, initiative.pick(state, now, [topic(f"k{i}")], None), now)
    assert initiative.pick(state, NOON + timedelta(days=2), [topic("k9")], None) is None  # two ignored: leave him be
    assert initiative.pick(state, NOON + timedelta(days=3, hours=1), [topic("k9")], None) is not None  # then try again
    answered = {}
    initiative.raised(answered, topic("a"), NOON)
    initiative.pick(answered, NOON + timedelta(hours=5), [], NOON + timedelta(minutes=10))
    assert answered["ignored"] == 0


def test_the_first_check_in_is_not_at_the_same_minute_every_day():
    times = {initiative.starts(NOON + timedelta(days=d)).time() for d in range(10)}
    assert len(times) > 5 and min(times) >= initiative.FROM


def test_what_there_is_to_talk_about():
    due = initiative.due_topics([("Physics quiz", NOON + timedelta(hours=3), "5:00 PM")], NOON)
    assert due[0].rank == 0 and "Is it in?" in due[0].moment.fallback
    assert not initiative.due_topics([("Physics quiz", NOON + timedelta(hours=20), "10:00 AM")], NOON)
    ask = initiative.follow_up_topics(["Ask how the physics midterm went"])[0]
    assert ask.moment.fallback == "How did the physics midterm go?" and ask.source.startswith("Ask")


def test_the_brain_is_told_what_was_said_first_once():
    lines = [(NOON - timedelta(hours=9), "old"), (NOON, "How did the quiz go?")]
    note = initiative.note_for(lines, NOON + timedelta(minutes=4))
    assert "How did the quiz go?" in note and "old" not in note
    assert lines == [] and initiative.note_for(lines, NOON) == ""


# ---------------------------------------------------------------- the server's side


async def test_the_server_asks_and_the_brain_hears_the_answer_in_context(monkeypatch, tmp_path):
    from sommus.server import Server

    path = tmp_path / "diary.md"
    diary.save(path, [diary.Entry(date(2026, 12, 21), "Quiz day.", [diary.FollowUp("Ask how the quiz went")])])
    sent = []
    server = Server.__new__(Server)
    server.state, server._save_state = {}, lambda: None
    server.store = SimpleNamespace(last_heard=lambda: None)
    server.cfg = SimpleNamespace(diary_path=path)
    server.say_as = {}

    async def busy(_now):
        return ""

    async def deliver(text, spoken, now, kind):
        sent.append((kind, text))

    async def write(moment, now):
        return moment.fallback

    at_desk = []

    async def away():
        return not at_desk

    server.busy = busy
    server.herald = SimpleNamespace(deliver=deliver, away=away)
    server.writer = SimpleNamespace(write=write)
    monkeypatch.setattr("sommus.server.campus.schedule_path", lambda: tmp_path / "none.toml")
    monkeypatch.setattr("sommus.server.campus.todo_path", lambda: tmp_path / "none.md")
    monkeypatch.setattr(Server, "check_in", REAL_CHECK_IN)
    now = NOON.astimezone()
    await server.check_in(now)
    assert sent == []  # the camera sees an empty chair: it waits
    at_desk.append(True)
    await server.check_in(now)
    await server.check_in(now + timedelta(minutes=1))
    assert sent == [("check-in", "How did the quiz go?")]
    assert not diary.open_follow_ups(diary.entries(path), date(2026, 12, 22))  # asked: crossed off


from sommus.server import Server as _Server  # noqa: E402

REAL_CHECK_IN = _Server.check_in


# ---------------------------------------------------------------- one character


def test_text_voice_and_first_words_are_the_same_person(tmp_path, monkeypatch):
    from fakes import config

    from sommus.brain.prompt import system_prompt

    text = system_prompt(config(tmp_path))
    voice = live.instructions("Sommus", "Jashan")
    for words in (persona.character("Jashan"), persona.manner("Jashan")):
        assert words in text and words in voice
    assert "not a butler" not in text


# ---------------------------------------------------------------- the diary


def test_background_jobs_are_not_his_day():
    rows = [
        ("2026-12-05T04:10:00", "[model-nightly] synthetic requests", "36 kept", "claude-haiku-5-5"),
        ("2026-12-05T09:00:00", "[overheard] no the other shelf", "", "gemini-live"),
        ("2026-12-05T13:00:00", "[initiative] check-in", "How did the quiz go?", "claude-haiku-5-5"),
        ("2026-12-05T13:01:00", "badly", "Ouch.", "claude-sonnet-5"),
    ]
    text = diary.transcript(rows)
    assert "synthetic" not in text and "shelf" not in text
    assert text.index("You, first: How did the quiz go?") < text.index("Him: badly")


def test_a_follow_up_is_not_copied_forward_every_night():
    known = [diary.Entry(date(2026, 11, 29), "x", [diary.FollowUp("Ask how Physics Quiz 8 prep went for Friday")])]
    assert diary._already_noted("Ask how the Physics Quiz 8 prep went", known, date(2026, 11, 30))
    assert not diary._already_noted("Ask how the linear algebra tutorial went", known, date(2026, 11, 30))
    assert not diary._already_noted("Ask how Physics Quiz 8 prep went", known, date(2026, 12, 25))


# ---------------------------------------------------------------- not answering the room

LAB_TALK = [  # made-up lines like the ones a lab group said to each other, each of them answered at the time
    "Did you finish the other half? I thought you had it. Huh?",
    "No, it's about three and a half. It was four before we moved it.",
    "Why not? That should work. I think that was the last one.",
    "Nice shelf.",
    "Is that the width of the outside? It should be the same as the lid, right?",
]


def test_local_mode_ignores_a_lab_group():
    assert all(live.for_local_mode(t, False, True, 5, 0) for t in LAB_TALK)  # in class
    unnamed, answered, since = 0, 0, 5
    for _ in range(20):  # the same room with no class on the schedule: it stops by itself
        for t in LAB_TALK:
            if live.for_local_mode(t, False, False, since, unnamed) is None:
                unnamed, answered = unnamed + 1, answered + 1
    assert answered == live.LOCAL_FOLLOW_UPS
    assert live.for_local_mode("Sommus, what's next", True, True, 500, 9) is None  # his name always gets through


def test_he_can_answer_a_question_without_the_wake_word():
    line = "How did the physics quiz go?"
    assert live.answers_first_line("not great honestly", line, 100.0, 106.0, False)
    assert live.answers_first_line("yeah", line, 100.0, 103.0, False)
    assert not live.answers_first_line("not great honestly", line, 100.0, 130.0, False)  # long after
    assert not live.answers_first_line("not great honestly", line, 0.0, 6.0, False)  # still talking
    assert not live.answers_first_line("not great honestly", line, 100.0, 106.0, True)  # in class
    assert not live.answers_first_line("did the physics quiz go", line, 100.0, 101.0, False)  # its own voice
    assert not live.answers_first_line("anything", "", 100.0, 101.0, False)


# ---------------------------------------------------------------- the cheaper model


def test_small_jobs_do_not_think_and_cost_a_tenth():
    assert budget.small_job("claude-haiku-5-5") == {"thinking": {"type": "disabled"}}
    assert budget.small_job("claude-haiku-4-5") == {}
    usage = Usage(input_tokens=1_000_000)
    assert usage.cost_usd("claude-haiku-5-5") == pytest.approx(0.10)


def test_when_he_was_last_heard_leaves_out_its_own_work(tmp_path):
    store = Store(tmp_path / "s.db")
    assert store.last_heard() is None
    store.start_turn("what's next")
    heard = store.last_heard()
    store.start_turn("[diary] 2026-12-05")
    assert heard and store.last_heard() == heard


async def test_old_thinking_is_never_sent_back_after_the_history_changed(tmp_path):
    from fakes import config

    from sommus.brain.loop import Brain
    from sommus.brain.nodes import NodeHub
    from sommus.brain.permissions import Policy

    async with NodeHub((), Policy()) as hub:
        brain = Brain(config(tmp_path), hub, Store(tmp_path / "b.db"), client=FakeModel())
        thought = SimpleNamespace(type="thinking", signature="x", thinking="")
        brain.messages = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": [thought, SimpleNamespace(type="text", text="hello")]},
            {"role": "user", "content": "and?"},
            {"role": "assistant", "content": [thought]},
        ]
        brain._drop_thinking()
    assert [b.text for b in brain.messages[1]["content"]] == ["hello"]
    assert brain.messages[3]["content"][0]["text"]  # never an empty turn


async def test_the_same_joke_twice_is_tried_again_once(writer):
    vitamins = Moment("supplement reminder", "Not logged today: multivitamin.", "TEMPLATE")
    first = said("Multivitamin, or is it still sitting on the counter?")
    again = said("The multivitamin is still sitting on the counter, I take it.")
    w, model, _ = writer(first, again, said("Multivitamin. It won't walk over."))
    await w.write(vitamins, NOON)
    assert await w.write(vitamins, NOON) == "Multivitamin. It won't walk over."
    assert "sitting on the counter" in model.requests[-1]["messages"][0]["content"].split("first try")[1]

    w, model, _ = writer(first, again, again)
    await w.write(vitamins, NOON)
    # an echo still beats the template, which never changes at all
    assert await w.write(vitamins, NOON) == "The multivitamin is still sitting on the counter, I take it."
    assert len(model.requests) == 3  # one retry, never a loop


def test_the_facts_own_words_may_come_back():
    due = Moment("deadline check", "The physics quiz is due today at 5:00 PM.", "T", ("5:00 PM",))
    line = "The physics quiz is due today at 5:00 PM. Done?"
    assert initiative.repeats(line, due, ["The physics quiz is due today at 5:00 PM. Ready?"]) == ""


def test_only_what_comes_after_the_last_tool_is_the_answer():
    from sommus.brain.loop import Answer, Notice, TextDelta, ToolStarted

    def answer(*events):
        a = Answer()
        for event in events:
            a.add(event)
        return a.text

    tool = ToolStarted("read_note", {}, None)
    assert answer(TextDelta("Checking."), tool, TextDelta("I need the "), tool, TextDelta("Nothing's due.")) == (
        "Nothing's due."
    )
    assert answer(TextDelta("Lamp's off."), tool) == "Lamp's off."  # said before the tool, nothing after
    assert answer(TextDelta("Two "), TextDelta("parts."), Notice("x")) == "Two parts."
    assert answer() == ""
