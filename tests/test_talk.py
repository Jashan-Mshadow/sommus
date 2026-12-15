"""`sommus talk`: the parts that decide things, without models, audio or the network."""

from types import SimpleNamespace

import numpy as np
import pytest

from sommus.brain.loop import TextDelta
from sommus.interfaces import talk


def test_brain_spec_picks_endpoint_and_key():
    url, key, model = talk.parse_brain("gemini:gemini-flash-lite-latest")
    assert "generativelanguage" in url and key == "GEMINI_API_KEY" and model == "gemini-flash-lite-latest"
    url, key, model = talk.parse_brain("groq:openai/gpt-oss-20b")
    assert "groq" in url and key == "GROQ_API_KEY" and model == "openai/gpt-oss-20b"
    with pytest.raises(ValueError):
        talk.parse_brain("claude-sonnet")


def test_live_declarations_become_pipecat_schemas():
    level = {"type": "object", "properties": {"level": {"type": "integer"}}, "required": ["level"]}
    decls = [
        {"name": "set_volume", "description": "Volume.", "parameters_json_schema": level},
        {"name": "get_battery", "description": "Battery.", "parameters_json_schema": {"type": "object"}},
    ]  # fmt: skip
    schemas = talk.tool_schemas(decls)
    assert [s.name for s in schemas] == ["set_volume", "get_battery"]
    assert schemas[0].required == ["level"] and schemas[1].properties == {}


def test_pin_and_dismiss_never_reach_the_model():
    assert talk.screen("two six eight one", expecting_pin=True).kind == "pin"
    assert talk.screen("that's all", expecting_pin=False).kind == "dismiss"
    assert talk.screen("   ", expecting_pin=False).kind == "drop"
    assert talk.screen("turn the volume down", expecting_pin=False).kind == "model"
    assert talk.screen("go to sleep now", expecting_pin=False, is_phrase=lambda t: "sleep" in t).kind == "sleep"


def test_gate_opens_on_wake_and_closes_when_quiet_but_not_mid_reply():
    gate = talk.Gate(idle_seconds=10)
    assert not gate.should_close(speaking=False, now=0)
    gate.open(now=0)
    assert gate.fresh
    assert not gate.should_close(speaking=False, now=5)
    assert not gate.should_close(speaking=True, now=50)  # still talking: wait
    assert gate.should_close(speaking=False, now=11)
    gate.open(now=20)
    gate.closing = True  # "that's all"
    assert gate.should_close(speaking=False, now=20.1)


class FakeGate:
    pending = None
    unlocked = False
    expecting = False


class FakeBrain:
    def __init__(self, decision="allowed"):
        import asyncio

        self.lock = asyncio.Lock()
        self.gate = FakeGate()
        self.decision = decision
        self.called = []

    async def handle(self, text, confirm=None):
        self.called.append(("ask", text))
        yield TextDelta("Your next class is at two.")

    async def call_tool(self, name, args, asked, model=""):
        self.called.append((name, args))
        return SimpleNamespace(text="Volume set.", decision=self.decision, is_error=False)


async def test_tools_go_through_the_server_and_overheard_ones_dont_run():
    brain = FakeBrain()
    runner = talk.ToolRunner(brain, in_class=lambda: True)
    runner.last_heard = "set the volume to 30"
    runner.addressed = runner.last_heard  # said right after the wake word
    assert await runner.run("set_volume", {"level": 30}) == "Volume set."
    runner.last_heard = "and then he said something about the volume"  # in class, not addressed
    reply = await runner.run("set_volume", {"level": 80})
    assert "Nothing was done" in reply and brain.called == [("set_volume", {"level": 30})]


async def test_ask_sommus_and_a_locked_tool():
    brain = FakeBrain(decision="needs_pin")
    runner = talk.ToolRunner(brain)
    runner.last_heard = runner.addressed = "what's my next class"
    assert await runner.run("ask_sommus", {"request": "what's my next class"}) == "Your next class is at two."
    assert "LOCKED" in await runner.run("read_messages", {})
    assert runner.locked


async def test_signatures_are_numbered_kept_and_sent_back():
    call = SimpleNamespace(id="call_1", index=None, extra_content={"google": {"thought_signature": "abc"}})
    chunk = SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(tool_calls=[call]))])

    async def stream():
        yield chunk

    sent = []

    class Completions:
        async def create(self, **params):
            sent.append(params)
            return stream()

    completions = Completions()
    saved = talk.keep_signatures(completions)
    async for _ in await completions.create(stream=True, messages=[{"role": "user", "content": "hi"}]):
        pass
    assert call.index == 0 and saved["call_1"]["google"]["thought_signature"] == "abc"
    messages = [{"role": "assistant", "tool_calls": [{"id": "call_1", "function": {"name": "x"}}]}]
    await completions.create(messages=messages)
    assert sent[-1]["messages"][0]["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "abc"}}


def test_file_source_plays_once_in_chunks_then_silence():
    opened = []
    source = talk.FileSource(np.ones(1000, dtype=np.float32), lead=0, tail=0, on_start=lambda: opened.append(1))
    assert source.started is None  # the clock waits for the first read, however long the models take to load
    first = source.read(0.01)
    assert opened == [1]
    source.started -= 10  # no waiting in a test
    second = source.read(0.01)
    assert len(first) == talk.CHUNK and len(second) == talk.CHUNK
    assert source.read(0.001) is None


def test_int16_round_trip():
    audio = np.array([0.0, 0.5, -0.5, 1.0], dtype=np.float32)
    assert np.allclose(talk.from_int16(talk.to_int16(audio)), audio, atol=1e-4)


def test_engine_switch_defaults_to_gemini_and_reads_the_local_file(tmp_path):
    from sommus.interfaces import cli

    assert cli.voice_engine(tmp_path) == "gemini"
    (tmp_path / "voice-engine").write_text("talk\n")
    assert cli.voice_engine(tmp_path) == "talk"
    (tmp_path / "voice-engine").write_text("nonsense\n")
    assert cli.voice_engine(tmp_path) == "gemini"


def test_the_pipeline_never_ends_itself_when_quiet():
    """Pipecat's default cancels a pipeline after 5 quiet minutes: fine for a call, wrong for an assistant."""
    import inspect

    source = inspect.getsource(talk.build)
    assert "idle_timeout_secs=None" in source and "cancel_on_idle_timeout=False" in source
    assert talk.START_SECONDS >= 120


def test_engine_switch_finds_the_live_process_from_ps():
    from sommus.interfaces import cli

    ps = (
        "  101 /bin/zsh /Users/j/sommus/scripts/sommus-live.command\n"
        "  102 /opt/homebrew/bin/uv run --quiet --no-sync sommus live\n"
        "  103 /Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python "
        "/Users/j/sommus/.venv/bin/sommus live\n"
        "  104 /Users/j/sommus/.venv/bin/python /Users/j/sommus/.venv/bin/sommus engine talk\n"
    )
    assert cli.live_pids(ps) == [103]


def test_hey_sommus_wakes_it_from_the_transcript_like_live_mode():
    """134 of 137 wake-ups on the Air (Nov 18 to 30) were "Hey Sommus" heard this way, not the Jarvis model."""
    from sommus.interfaces.voice import heard_wake, wake_pattern

    phrases = wake_pattern(["sommus", "hey sommus", "hey jarvis"])
    assert heard_wake("Hey Sommus, turn the volume down", phrases) == "turn the volume down"
    assert heard_wake("what time is it, Sommus?", phrases) == "what time is it"
    assert heard_wake("I'm working on Sommus tonight", phrases) is None


async def test_a_turn_with_nothing_said_never_reaches_the_model():
    sent = []

    class Completions:
        async def create(self, **params):
            sent.append(params)

    completions = Completions()
    talk.keep_signatures(completions)
    stream = await completions.create(stream=True, messages=[{"role": "system", "content": "be brief"}])
    assert [chunk async for chunk in stream] == [] and sent == []


def test_voices_are_named_files_and_the_local_choice_wins(tmp_path):
    assert {"butler", "butler-female"} <= set(talk.voices())
    assert talk.voice_path(tmp_path, None).endswith("assets/voices/butler.wav")  # the default
    assert talk.voice_path(tmp_path, "") is None  # the model's own voice
    (tmp_path / "talk-voice").write_text("butler-female\n")
    assert talk.voice_path(tmp_path, "butler").endswith("butler-female.wav")
    (tmp_path / "talk-voice").write_text("nobody\n")
    assert talk.voice_path(tmp_path, "butler") is None


def test_the_own_voice_hears_with_whisper_and_speaks_with_pocket():
    assert "whisper" in talk.DEFAULT_EAR and "pocket" in talk.DEFAULT_MOUTH


def test_live_keeps_the_always_on_mac_awake(monkeypatch):
    from sommus.interfaces import cli

    started = []
    monkeypatch.setattr(cli.subprocess, "Popen", lambda args, **kw: started.append(args))
    assert cli.keep_mac_awake()
    assert started[0][:3] == ["/usr/bin/caffeinate", "-i", "-w"] and started[0][3] == str(cli.os.getpid())


@pytest.mark.parametrize(
    ("said", "tool", "args"),
    [
        ("Turn the volume down to 30.", "set_volume", {"level": 30}),
        ("set brightness to 50", "set_brightness", {"level": 50}),
        ("pause the music", "media_control", {"action": "pause"}),
        ("turn off the fan", "plug_off", {"plug": "fan"}),
    ],
)
def test_quick_requests_start_their_tool_without_the_model(said, tool, args):
    found = talk.quick_match(said)
    assert found is not None and found.tool == tool and found.args == args


@pytest.mark.parametrize(
    "said",
    [
        "what's the capital of Canada",
        "turn the volume down to 30 and open spotify",
        "a bit louder",  # relative: needs the current level first
        "remind me to call home",
        "read my email",
    ],
)
def test_everything_else_still_goes_to_the_model(said):
    assert talk.quick_match(said) is None


def test_what_a_fast_tool_says():
    from sommus.interfaces.live import LOCKED, SILENT

    volume = talk.quick_match("volume to 30")
    from sommus.brain import fastpath

    assert talk.fast_reply(volume, "Volume set to 30%.") == fastpath.say_level("volume", 30)
    assert talk.fast_reply(volume, SILENT) is None
    assert talk.fast_reply(volume, LOCKED) == "That needs your PIN."
    assert talk.fast_reply(talk.quick_match("pause the music"), "Paused.")
