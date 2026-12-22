"""Live mode against a fake Gemini session: audio, interruptions, tools, the PIN, and the log."""

from types import SimpleNamespace

import numpy as np
import pytest
from fakes import FakeModel, build_node, config, text_reply
from mcp import Client

from sommus.brain import pin
from sommus.brain.loop import Brain
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy
from sommus.brain.store import Store
from sommus.interfaces import live


class FakeSession:
    def __init__(self):
        self.sent_text, self.sent_audio, self.responses = [], [], []

    async def send_realtime_input(self, audio=None, text=None, **kwargs):
        if text is not None:
            self.sent_text.append(text)
        if audio is not None:
            self.sent_audio.append(audio)

    async def send_tool_response(self, function_responses):
        self.responses.extend(function_responses)

    async def send_client_content(self, turns, turn_complete=True):
        self.sent_text.append(turns.parts[0].text)

    async def close(self):
        pass


class FakePlayer:
    def __init__(self):
        self.played, self.flushed = [], 0

    def enqueue(self, audio):
        self.played.append(audio)

    def flush(self):
        self.flushed += 1


def message(**content):
    return SimpleNamespace(
        server_content=SimpleNamespace(
            **{
                "interrupted": None,
                "input_transcription": None,
                "output_transcription": None,
                "model_turn": None,
                "turn_complete": None,
                **content,
            }
        ),
        tool_call=None,
        tool_call_cancellation=None,
        session_resumption_update=None,
        go_away=None,
    )


def tool_message(name, args, id="call_1"):
    msg = message()
    msg.server_content = None
    msg.tool_call = SimpleNamespace(function_calls=[SimpleNamespace(id=id, name=name, args=args)])
    return msg


async def conversation(tmp_path, *replies, pin_tools=()):
    from dataclasses import replace

    node, calls = build_node()
    hub = NodeHub((), Policy())
    await hub.__aenter__()
    await hub.add("test", Client(node))
    cfg = replace(config(tmp_path, ask=False), pin_tools=pin_tools)
    brain = Brain(cfg, hub, Store(tmp_path / "t.db"), client=FakeModel(*replies), voice=True)
    shown, logged, pins = [], [], []
    conv = live.LiveConversation(
        FakeSession(), brain, FakePlayer(), shown.append, lambda **k: logged.append(k), lambda: pins.append(1)
    )
    return conv, hub, calls, shown, logged, pins


def test_audio_goes_both_ways_as_16_bit_pcm():
    audio = np.array([0.0, 0.5, -0.5, 1.0], dtype=np.float32)
    back = live.from_pcm16(live.to_pcm16([audio]))
    assert np.allclose(back, audio, atol=1e-4)


def test_gemini_gets_the_quick_tools_and_ask_sommus_only():
    tools = [
        {"name": "set_volume", "description": "Set volume.", "input_schema": {"type": "object", "title": "x"}},
        {"name": "send_email", "description": "Send.", "input_schema": {"type": "object"}},
    ]
    names = [d["name"] for d in live.declarations(tools)]
    assert names == ["set_volume", "ask_sommus"]  # email is reached through the Claude brain, with its rules
    assert "title" not in live.declarations(tools)[0]["parameters_json_schema"]


async def test_speech_plays_and_talking_over_it_stops_it(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    part = SimpleNamespace(inline_data=SimpleNamespace(data=live.to_pcm16([np.zeros(240, dtype=np.float32)])))
    await conv.handle_message(message(model_turn=SimpleNamespace(parts=[part])))
    await conv.handle_message(message(interrupted=True))
    assert len(conv.player.played) == 1 and conv.player.flushed == 1
    await hub.__aexit__(None, None, None)


async def test_a_finished_exchange_is_shown_logged_and_stored(tmp_path):
    conv, hub, _, shown, logged, _ = await conversation(tmp_path)
    await conv.handle_message(message(input_transcription=SimpleNamespace(text="how's it going")))
    await conv.handle_message(message(output_transcription=SimpleNamespace(text="Not bad.")))
    await conv.handle_message(message(turn_complete=True))

    assert any("how's it going" in line for line in shown) and any("Not bad." in line for line in shown)
    assert logged[0]["text"] == "how's it going" and logged[0]["said"] == "Not bad."
    rows = conv.brain.store._db.execute("SELECT user_text, model FROM turns").fetchall()
    assert rows == [("how's it going", "gemini-live")]
    await hub.__aexit__(None, None, None)


async def test_a_pin_said_to_gemini_is_hidden_on_screen(tmp_path):
    conv, hub, _, shown, logged, _ = await conversation(tmp_path)
    await conv.handle_message(message(input_transcription=SimpleNamespace(text="my pin is 2684")))
    await conv.handle_message(message(turn_complete=True))
    assert "2684" not in str(shown) and "2684" not in str(logged)
    await hub.__aexit__(None, None, None)


async def test_saying_thats_all_ends_the_conversation(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    await conv.handle_message(message(input_transcription=SimpleNamespace(text="That's all.")))
    await conv.handle_message(message(turn_complete=True))
    assert conv.dismissed
    await hub.__aexit__(None, None, None)


async def test_a_direct_tool_runs_through_the_brain_and_answers_gemini(tmp_path):
    conv, hub, calls, *_ = await conversation(tmp_path)
    await conv.run_tool(SimpleNamespace(id="c1", name="peek", args={}))
    assert calls == ["peek"]
    assert conv.session.responses[0].response == {"result": "all quiet"} and conv.session.responses[0].id == "c1"
    await hub.__aexit__(None, None, None)


async def test_ask_sommus_hands_the_request_to_claude(tmp_path):
    conv, hub, *_ = await conversation(tmp_path, text_reply("Why did calculus break up? Too many limits."))
    await conv.run_tool(SimpleNamespace(id="c2", name="ask_sommus", args={"request": "tell me a calculus joke"}))
    assert conv.session.responses[0].response == {"result": "Why did calculus break up? Too many limits."}
    await hub.__aexit__(None, None, None)


async def test_a_slow_lookup_gets_a_holding_line_and_a_quick_one_does_not(tmp_path, monkeypatch):
    """Gemini never fills a slow lookup by itself: Sommus nudges it to say "one sec" so there's no dead air."""
    import asyncio

    monkeypatch.setattr(live, "HOLD_SECONDS", 0.01)
    conv, hub, *_ = await conversation(tmp_path)

    async def slow():
        await asyncio.sleep(0.05)
        return "Physics at 2:30.", False

    assert await conv.hold_while("c5", slow()) == ("Physics at 2:30.", False)
    assert conv.session.sent_text == [live.HOLDING_NUDGE]

    async def quick():
        return "Done.", False

    conv.session.sent_text.clear()
    monkeypatch.setattr(live, "HOLD_SECONDS", 1.0)
    await conv.hold_while("c6", quick())
    assert conv.session.sent_text == []
    await hub.__aexit__(None, None, None)


async def test_ask_sommus_is_non_blocking_and_answers_when_gemini_is_idle(tmp_path):
    from google.genai import types

    assert live.ASK_SOMMUS["behavior"] == "NON_BLOCKING"
    conv, hub, *_ = await conversation(tmp_path, text_reply("Physics at 2:30."))
    await conv.run_tool(SimpleNamespace(id="c7", name="ask_sommus", args={"request": "next class"}))
    assert conv.session.responses[0].scheduling == types.FunctionResponseScheduling.WHEN_IDLE
    await hub.__aexit__(None, None, None)


async def test_a_locked_tool_switches_to_listening_for_the_pin_on_the_mac(tmp_path):
    """The PIN must never be said to Google: Gemini is told to ask for it, and the mic goes local."""
    pin.set_pin(tmp_path, "5173")
    conv, hub, calls, _, _, pins = await conversation(tmp_path, pin_tools=("peek",))
    conv.exchange.heard.append("check my stuff")
    await conv.run_tool(SimpleNamespace(id="c3", name="peek", args={}))

    assert calls == [] and pins == [1]
    assert conv.session.responses[0].response["result"].startswith("LOCKED")
    assert conv.brain.gate.pending == "check my stuff"  # replayed once the PIN is heard
    await hub.__aexit__(None, None, None)


async def test_a_tool_gemini_gave_up_on_gets_no_answer(tmp_path):
    conv, hub, calls, *_ = await conversation(tmp_path)
    conv.cancelled.add("c4")
    await conv.run_tool(SimpleNamespace(id="c4", name="peek", args={}))
    assert calls == ["peek"] and conv.session.responses == []
    await hub.__aexit__(None, None, None)


async def test_an_answer_cancelled_by_our_own_holding_line_is_still_said(tmp_path):
    """The holding line is a new turn and can cancel the pending call: the answer was printed but never spoken."""
    conv, hub, *_ = await conversation(tmp_path, text_reply("Physics at 2:30."))
    conv.cancelled.add("c8")
    conv.nudged["c8"] = 5.0
    conv.last_interrupt = 1.0  # he last talked over it before the holding line
    await conv.run_tool(SimpleNamespace(id="c8", name="ask_sommus", args={"request": "next class"}))
    assert conv.session.responses == []
    assert len(conv.session.sent_text) == 1
    assert conv.session.sent_text[0].startswith("[Sommus: the lookup you were waiting on has finished")
    assert not conv.session.sent_text[0].endswith("The answer: ]")  # the answer rode along
    await hub.__aexit__(None, None, None)


async def test_an_answer_he_talked_over_after_the_holding_line_is_dropped(tmp_path):
    conv, hub, *_ = await conversation(tmp_path, text_reply("Physics at 2:30."))
    conv.cancelled.add("c9")
    conv.nudged["c9"] = 5.0
    conv.last_interrupt = 6.0  # he spoke after the holding line
    await conv.run_tool(SimpleNamespace(id="c9", name="ask_sommus", args={"request": "next class"}))
    assert conv.session.responses == [] and conv.session.sent_text == []
    await hub.__aexit__(None, None, None)


async def test_the_resume_handle_and_goodbye_are_remembered(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    msg = message()
    msg.server_content = None
    msg.session_resumption_update = SimpleNamespace(new_handle="h-123")
    msg.go_away = SimpleNamespace(time_left="5s")
    await conv.handle_message(msg)
    assert conv.handle == "h-123" and conv.going_away
    await hub.__aexit__(None, None, None)


def test_the_key_comes_from_the_gemini_cli_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(live.Path, "home", lambda: tmp_path)
    (tmp_path / ".gemini").mkdir()
    (tmp_path / ".gemini/.env").write_text("GEMINI_API_KEY=abc\n")
    assert live.gemini_key() == "abc"
    (tmp_path / ".gemini/.env").write_text("")
    with pytest.raises(RuntimeError, match="aistudio"):
        live.gemini_key()


def test_the_relay_brain_hands_back_plain_results(tmp_path):
    """Claude's jokes and PIN questions, relayed through Gemini, sounded wrong (voice.log, 2026-09-28)."""
    from sommus.brain.prompt import system_prompt

    relay = system_prompt(config(tmp_path, ask=False), relay=True)
    assert "Relay mode" in relay and "Alfred" not in relay and "LOCKED" in relay
    assert "Alfred" in system_prompt(config(tmp_path, ask=False), voice=True)


async def test_tools_are_checked_against_his_words_never_sommus_own(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    await conv.handle_message(message(input_transcription=SimpleNamespace(text="turn it down a bit")))
    await conv.handle_message(message(turn_complete=True))  # the exchange ends before the tool runs
    conv.brain.messages = [{"role": "assistant", "content": "Tomorrow is purely classes."}]
    await conv.run_tool(SimpleNamespace(id="c5", name="peek", args={}))
    assert conv.brain._asked == "turn it down a bit"
    await hub.__aexit__(None, None, None)


def test_the_instructions_keep_the_sarcasm_and_cut_the_filler():
    """He likes the quips (2026-09-28); what grated was filler and Claude's jokes relayed second-hand."""
    butler = live.instructions("Sommus", "Jashan")
    assert "Alfred" in butler and '"sir"' in butler and "light touch" in butler and "never more than one" in butler
    assert "Answer those directly" in butler and "anything else?" in butler and "don't reply at all" in butler
    assert "One sec" not in butler
    assert "teenager" in live.instructions("Sommus", "Jashan", persona="teen")
    assert "a pirate" in live.instructions("Sommus", "Jashan", persona="You are a pirate.")


def test_every_voice_has_a_description():
    assert len(live.VOICES) == 30 and all(live.VOICES.values())


def test_the_pin_unlock_is_written_into_claudes_conversation(tmp_path):
    brain = Brain.__new__(Brain)
    brain.messages = []
    brain.note_unlocked()
    assert "unlocked" in str(brain.messages)


def test_no_voice_named_means_googles_default():
    assert live.live_config("x", [live.ASK_SOMMUS], "", "low", None).speech_config is None
    named = live.live_config("x", [live.ASK_SOMMUS], "Kore", "low", None)
    assert named.speech_config.voice_config.prebuilt_voice_config.voice_name == "Kore"


def test_an_ended_weekly_plan_is_not_read_out_as_todays(tmp_path):
    from datetime import date

    from sommus.brain import campus

    todo = tmp_path / "TODO.md"
    todo.write_text("# TODO\n\n## Week of Mon Sept 21 – Sun Sept 27 (plan)\n- [ ] gym\n\n## Done\n")
    assert campus.plan_ended(todo, date(2026, 9, 28)).startswith("Week of Mon Sept 21")
    assert campus.plan_ended(todo, date(2026, 9, 27)) is None  # still this week
    todo.write_text("# TODO\n\n## This week\n- [ ] gym\n")
    assert campus.plan_ended(todo, date(2026, 9, 28)) is None  # no dates: can't tell, read it


def test_the_instructions_give_the_date_and_say_to_stay_quiet_when_not_addressed():
    from datetime import datetime

    text = live.instructions("Sommus", "Jashan", now=datetime(2026, 11, 4, 21, 43))
    assert "Wednesday, November 4, 2026, 9:43 PM" in text
    assert "already over" in text and "Jarvis" in text
    assert "Only reply when he is talking to you" in text


def test_a_dropped_connection_says_why_not_just_its_type():
    class Closed(Exception):
        code = 1011
        message = "Internal error occurred."

    assert live.reason(Closed()) == "Closed 1011: Internal error occurred."
    assert live.reason(TimeoutError("timed out during opening handshake")) == (
        "TimeoutError: timed out during opening handshake"
    )


# ------------------------------------------------------------------ overheard speech (2026-11-09)


async def spoken(conv, text):
    await conv.handle_message(message(input_transcription=SimpleNamespace(text=text)))


async def test_a_fragment_heard_by_the_microphone_runs_no_tool_and_gets_no_reply(tmp_path):
    conv, hub, calls, shown, logged, _ = await conversation(tmp_path)
    conv.in_class = lambda: False
    await spoken(conv, "and then the")
    await conv.run_tool(SimpleNamespace(id="c1", name="peek", args={}))
    assert calls == []  # the tool never ran
    assert "Say nothing" in conv.session.responses[0].response["result"]
    assert logged[-1]["outcome"].startswith("ignored: overheard") and logged[-1]["text"] == "and then the"
    rows = conv.brain.store._db.execute("SELECT user_text, reply FROM turns").fetchall()
    assert rows == [("[overheard] and then the", "")]  # logged, not answered
    await hub.__aexit__(None, None, None)


async def test_nothing_runs_for_speech_in_a_class_block_but_his_name_gets_through(tmp_path):
    conv, hub, calls, *_ = await conversation(tmp_path)
    conv.in_class = lambda: True
    await spoken(conv, "what is the weather today")
    await conv.run_tool(SimpleNamespace(id="c1", name="peek", args={}))
    assert calls == []
    conv.exchange = live.Exchange()
    await spoken(conv, "hey sommus what's the weather")
    await conv.run_tool(SimpleNamespace(id="c2", name="peek", args={}))
    assert calls == ["peek"]
    await hub.__aexit__(None, None, None)


async def test_the_request_that_came_with_the_wake_phrase_is_meant_even_in_class(tmp_path):
    conv, hub, calls, *_ = await conversation(tmp_path)
    conv.in_class = lambda: True
    await conv.send_text("what's next", spoken=True)
    await conv.run_tool(SimpleNamespace(id="c1", name="peek", args={}))
    assert calls == ["peek"]
    await hub.__aexit__(None, None, None)


async def test_typed_requests_are_never_dropped(tmp_path):
    conv, hub, calls, *_ = await conversation(tmp_path)
    conv.in_class = lambda: True
    await conv.send_text("ok")  # typed: a fragment, in a class, with no wake phrase
    await conv.run_tool(SimpleNamespace(id="c1", name="peek", args={}))
    assert calls == ["peek"]
    await hub.__aexit__(None, None, None)


async def test_a_spoken_set_volume_needs_a_number_or_a_volume_word(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    conv.in_class = lambda: False
    await spoken(conv, "I think that is a really interesting point")  # long enough to not be a fragment
    assert conv.overheard_reason("set_volume", conv.last_heard) == "the volume or brightness wasn't asked for"
    assert conv.overheard_reason("peek", conv.last_heard) is None
    assert conv.overheard_reason("set_volume", "turn the volume down a bit") is None
    assert conv.overheard_reason("set_volume", "set it to 30") is None
    await hub.__aexit__(None, None, None)


async def test_also_do_the_pro_right_after_a_level_change_is_not_overheard(tmp_path):
    """22:17: "You only did the MacBook Air. Can you also do the MacBook Pro?" was dropped: no level word in it."""
    import time

    conv, hub, *_ = await conversation(tmp_path)
    conv.in_class = lambda: False
    follow = "You only did the MacBook Air. Can you also do the MacBook Pro?"
    assert conv.overheard_reason("set_brightness", follow) == "the volume or brightness wasn't asked for"
    conv.level_changed["brightness"] = time.monotonic()  # the Air's brightness just changed
    assert conv.overheard_reason("set_brightness", follow) is None
    assert conv.overheard_reason("set_volume", follow) is not None  # a different level is still unasked
    await hub.__aexit__(None, None, None)


async def test_a_short_answer_right_after_sommus_spoke_is_a_follow_up(tmp_path):
    conv, hub, *_ = await conversation(tmp_path)
    conv.in_class = lambda: False
    assert conv.overheard_reason("peek", "yes") is not None
    conv.last_spoke = live.time.monotonic()
    assert conv.overheard_reason("peek", "yes") is None
    await hub.__aexit__(None, None, None)


def test_instructions_hold_the_time_his_name_and_last_time(tmp_path):
    from datetime import date, datetime

    from sommus.brain import diary
    from sommus.brain.diary import Entry, FollowUp

    path = tmp_path / "Diary.md"
    diary.save(path, [Entry(date(2026, 12, 14), "He did 2 of 4 ECE 105 practice finals.",
                            [FollowUp("Ask if the third practice final went better")])])  # fmt: skip
    recent = live.recent_context(path, date(2026, 12, 15))
    assert recent.startswith("Yesterday: He did 2 of 4") and "third practice final" in recent
    said = live.instructions("Sommus", "Jashan", now=datetime(2026, 12, 15, 14, 0), recent=recent)
    assert "Tuesday, December 15, 2026, 2:00 PM" in said and "Use his name now and then" in said
    assert "What you remember from last time: Yesterday" in said
    assert live.recent_context(None) == ""


def test_talk_lines_never_repeat_back_to_back():
    from sommus.interfaces import talk

    said = [talk.pick_line("wake", talk.WAKE_REPLIES) for _ in range(20)]
    assert all(a != b for a, b in zip(said, said[1:], strict=False))


def test_the_moment_note_says_the_time_and_night(monkeypatch):
    from datetime import datetime

    from sommus import night

    monkeypatch.setattr(night, "FORCED", None)
    assert live.moment_note(datetime(2026, 12, 15, 14, 5)) == "[Now: Tuesday, December 15, 2:05 PM.] "
    assert "It's night" in live.moment_note(datetime(2026, 12, 15, 2, 5))
