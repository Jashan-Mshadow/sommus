"""`sommus talk`: Sommus's own voice. Ear, brain and mouth are pieces Sommus picks, not one Google model.

Why (vault: Portfolio/Projects/Sommus — Voice Options.md, 2026-11-29 and 12-01): Gemini Live dropped or failed to
connect in about 1 conversation in 3 (17 of 51 wake-ups, Nov 23-29), answered most things with its own brain, and
only has Google's voices. Here only the brain call leaves the Mac, as one plain request that can be retried:

    mic (echo-cancelled DuplexAudio) -> wake gate ("Hey Sommus" by Whisper, "Hey Jarvis" by openWakeWord)
      -> Silero VAD + Smart Turn v3 (has he finished?) -> Whisper (speech to text, on the Mac)
      -> PIN / sleep phrase / dismiss check (never sent to the model)
      -> a free chat model (Gemini Flash-Lite, or Groq) with the quick Mac tools + ask_sommus (Claude, his data)
      -> Pocket TTS in the butler voice (assets/voices, on the Mac, sentence by sentence) -> speaker

Version 2 (2026-12-01 evening). Version 1 used Parakeet 110M and Chatterbox Turbo: on the Air Parakeet misheard
him, Chatterbox's voice wasn't liked, and at 2.8 GB the Air stalled its mic and crashed. Whisper is the ear live
mode already trusts (and the wake check loads it anyway); Pocket TTS (100M) speaks ~12x faster than real time on
the Pro. First audio, Pro, headless: 0.9 s (version 1: 1.7 to 2.1 s). Flash-Lite picked the right tool 16/16.

The microphone and the speaker are one swappable pair (`AudioSource` / `AudioSink`): a Mac now, a file in tests,
an ESP32 satellite over a WebSocket later. Gemini Live (`sommus live`) stays the default until this wins an A/B.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

MIC_RATE = 16_000
OUT_RATE = 24_000
CHUNK = 512  # DuplexAudio's mic chunk at 16 kHz (32 ms)
AHEAD_SECONDS = 0.15  # audio handed to the speaker ahead of real time: little, so an interruption stops it fast
HOLD_SECONDS = 1.2  # ask_sommus slower than this gets a holding line
BRAIN_SLIPPED = "Sorry, sir, my brain slipped. Say that again?"
START_SECONDS = 300.0  # model download + load before the first word can be heard
HOLDING_LINES = ("One sec.", "Just a moment.", "Checking.", "Give me a second.", "On it.", "Bear with me.")
WAKE_REPLIES = ("Yes, sir?", "Sir?", "I'm here.", "Go on.", "Listening.", "Mm?")
_last_line: dict[str, str] = {}


def pick_line(kind: str, options: tuple[str, ...]) -> str:
    """One of a few short lines, never the one said last time for the same moment: one fixed line felt static."""
    import random

    choices = [o for o in options if o != _last_line.get(kind)] or list(options)
    _last_line[kind] = random.choice(choices)
    return _last_line[kind]


# Free brains with an OpenAI-compatible endpoint: one code path for both. "gemini:<model>" uses the AI Studio key
# Sommus already has; "groq:<model>" needs GROQ_API_KEY (free, no card).
BRAINS = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
}
DEFAULT_BRAIN = "gemini:gemini-flash-lite-latest"
DEFAULT_EAR = "mlx-community/whisper-small.en-mlx"  # Parakeet 110M misheard his voice on the Air (2026-12-01)
DEFAULT_MOUTH = "mlx-community/pocket-tts"  # 100M: ~12x real time on the Pro, light enough for the Air
DEFAULT_VOICE = "butler"  # assets/voices/<name>.wav: designed with Qwen3-TTS VoiceDesign, copied by the mouth
VOICES_DIR = Path(__file__).resolve().parents[3] / "assets" / "voices"


def voice_path(data_dir: Path, configured: str | None) -> str | None:
    """The reference WAV the mouth speaks like: data/talk-voice (`sommus engine talk <voice>`) wins over [talk]
    voice; a name means assets/voices/<name>.wav; "" means the model's own default voice."""
    try:
        chosen = (data_dir / "talk-voice").read_text().strip()
    except OSError:
        chosen = ""
    name = chosen or (DEFAULT_VOICE if configured is None else configured)
    if not name:
        return None
    named = VOICES_DIR / f"{name}.wav"
    return str(named) if named.exists() else (name if Path(name).exists() else None)


def voices() -> list[str]:
    return sorted(p.stem for p in VOICES_DIR.glob("*.wav"))


# One thread for every MLX call (ear and mouth): MLX work from several threads at once is asking for trouble.
_MLX = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sommus-mlx")


async def on_mlx(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(_MLX, lambda: fn(*args, **kwargs))


def parse_brain(spec: str) -> tuple[str, str, str]:
    """ "gemini:gemini-flash-lite-latest" -> (base_url, key env var, model)."""
    kind, _, model = spec.partition(":")
    if kind not in BRAINS or not model:
        raise ValueError(f"[talk] brain must be one of {', '.join(BRAINS)} plus ':<model>', not {spec!r}")
    base_url, key_env = BRAINS[kind]
    return base_url, key_env, model


def brain_key(key_env: str) -> str:
    if key_env == "GEMINI_API_KEY":
        from sommus.interfaces.live import gemini_key

        return gemini_key()
    key = os.environ.get(key_env, "").strip()
    if not key:
        raise RuntimeError(f"No {key_env} in .env (free at console.groq.com), or use [talk] brain = '{DEFAULT_BRAIN}'.")
    return key


def tool_schemas(declarations: list[dict[str, Any]]):
    """live.declarations() (Gemini's format) -> Pipecat FunctionSchemas, so both voices offer the same tools."""
    from pipecat.adapters.llm.schemas.function_schema import FunctionSchema

    out = []
    for d in declarations:
        schema = d.get("parameters_json_schema") or {}
        out.append(
            FunctionSchema(
                name=d["name"],
                description=d.get("description", ""),
                properties=schema.get("properties") or {},
                required=list(schema.get("required") or []),
            )
        )
    return out


def talk_instructions(name: str, user: str, persona: str = "butler", now: datetime | None = None) -> str:
    """Live mode's instructions (same character, same tool rules), plus what changes when the words are read by a
    text-to-speech voice instead of spoken by the model itself."""
    from sommus.interfaces.live import instructions

    return (
        instructions(name, user, persona=persona, now=now)
        + """

Your words are read aloud by a speech voice, so write only what should be heard: no markdown, lists, emoji,
asterisks or stage directions; write numbers and units the way they're said ("forty percent", "two thirty").
The words you hear came through speech recognition: if a word looks misheard, go with the obvious meaning.
If he says nothing that needs a reply, answer with an empty message."""
    )


class SignedStream:
    """A model stream, passed through, that (1) numbers tool calls Gemini streams without an index (Pipecat read the
    missing index as a second, nameless call, 2026-12-01) and (2) keeps each call's thought signature."""

    def __init__(self, stream, saved: dict[str, Any]):
        self.stream, self.saved = stream, saved
        self.ids: list[str] = []

    def __aiter__(self):
        return self._chunks()

    async def _chunks(self):
        async for chunk in self.stream:
            for choice in getattr(chunk, "choices", None) or []:
                for call in getattr(choice.delta, "tool_calls", None) or []:
                    if call.id and call.id not in self.ids:
                        self.ids.append(call.id)
                    if call.index is None:
                        call.index = max(len(self.ids) - 1, 0)
                    extra = getattr(call, "extra_content", None)
                    if call.id and extra:
                        self.saved[call.id] = extra
            yield chunk

    async def close(self) -> None:
        if hasattr(self.stream, "close"):
            await self.stream.close()


async def _no_chunks():
    return
    yield


def keep_signatures(completions) -> dict[str, Any]:
    """Gemini 3 refuses a tool result unless the call it answers comes back with its thought signature ("Function
    call is missing a thought_signature", HTTP 400, 2026-12-01), and Pipecat's context doesn't keep it. This wraps
    the OpenAI client's `create`: signatures are noted as calls stream in and put back on the next request."""
    original = completions.create
    saved: dict[str, Any] = {}

    async def create(**params):
        for message in params.get("messages") or []:
            for call in (message.get("tool_calls") or []) if isinstance(message, dict) else []:
                if call.get("id") in saved and "extra_content" not in call:
                    call["extra_content"] = saved[call["id"]]
        messages = params.get("messages") or []
        if params.get("stream") and not any(isinstance(m, dict) and m.get("role") == "user" for m in messages):
            # A turn ended with nothing for the model (noise, or words the Screen kept back): Gemini answers an
            # empty conversation with HTTP 400, which read as a broken brain (2026-12-01). Say nothing instead.
            return SignedStream(_no_chunks(), saved)
        result = await original(**params)
        return SignedStream(result, saved) if params.get("stream") else result

    completions.create = create
    return saved


# ------------------------------------------------------------------- what happens to his words before the model


@dataclass
class Gate:
    """Whether the conversation is open: the wake word opens it, quiet or "that's all" closes it."""

    idle_seconds: float = 20.0
    is_open: bool = False
    last_activity: float = 0.0
    closing: bool = False  # "that's all": close once the reply has played
    fresh: bool = False  # nothing heard yet since the wake word: the next words are meant for Sommus

    def open(self, now: float | None = None) -> None:
        self.is_open, self.closing, self.fresh = True, False, True
        self.last_activity = time.monotonic() if now is None else now

    def touch(self, now: float | None = None) -> None:
        self.last_activity = time.monotonic() if now is None else now

    def should_close(self, speaking: bool, now: float | None = None) -> bool:
        if not self.is_open or speaking:
            return False
        now = time.monotonic() if now is None else now
        return self.closing or now - self.last_activity > self.idle_seconds

    def close(self) -> None:
        self.is_open, self.closing = False, False


@dataclass
class Heard:
    """What to do with one transcript before the chat model sees it."""

    kind: str  # "model" (pass on), "pin" (to the server's PIN check), "sleep" (hard sleep phrase), "dismiss", "drop"
    text: str
    reason: str = ""


# ------------------------------------------------------------------- early tool start: the fast path first

# Quick, reversible things the brain's $0 fast path already understands exactly. Said to talk, they went through
# two model round trips (call the tool, then word the result): 4.5 to 6.5 s on the Pro, against ~2 s for a plain
# answer (scripts/voice_ab.py, 2026-12-15). With `[talk] fast_path = true` the tool starts the moment the
# transcript is in, through the same server rules, and a fixed short line is said: no model at all.
FAST_TOOLS = frozenset({
    "set_volume", "set_brightness", "media_control", "set_mute", "plug_on", "plug_off", "ble_plug_on", "ble_plug_off",
})  # fmt: skip


def quick_match(text: str):
    """The fast-path match for `text` when it is one of FAST_TOOLS with fixed arguments, else None. Relative
    changes ("a bit louder") need the current level first and stay with the model for now."""
    from sommus.brain import fastpath

    try:
        found = fastpath.match(text, None, None, None, lambda: {})
    except Exception:
        return None
    if found is None or found.tool not in FAST_TOOLS or found.read_tool or found.delta or found.local:
        return None
    return found


def fast_reply(found, result: str) -> str | None:
    """What to say after a fast tool ran. None: say nothing (overheard)."""
    from sommus.brain import fastpath
    from sommus.interfaces.live import LOCKED, SILENT

    if result == SILENT:
        return None
    if result == LOCKED:
        return "That needs your PIN."
    if result.startswith(("That failed", "Didn't", "Error", "Unknown tool")):
        return result[:160]
    if found.intent in ("volume", "brightness") and "level" in found.args:
        return fastpath.say_level(found.intent, int(found.args["level"]))
    if found.phrase is not None:
        try:
            return found.phrase(result)
        except Exception:
            pass
    return pick_line("done", ("Done.", "There you go.", "Sure.", "Done, sir."))


def night_quiet() -> bool:
    from sommus import night

    return night.now_quiet()


def unlocked_reply(reply: str) -> bool:
    """The PIN worked: he's waiting on that answer, so it is said even at night (short)."""
    return reply.startswith("Unlocked")


def screen(text: str, *, expecting_pin: bool, is_phrase: Callable[[str], bool] | None = None) -> Heard:
    """The PIN and the sleep phrase stay between this Mac and Sommus's server: never sent to the chat model."""
    from sommus.brain import pin
    from sommus.brain.fastpath import DISMISS

    text = text.strip()
    if not text:
        return Heard("drop", "", "nothing heard")
    # The phrase first: it holds a PIN word and digits, and checked second it went to the PIN check (2026-12-15).
    if is_phrase is not None and is_phrase(text):
        return Heard("sleep", text)
    from sommus import sleepmode

    if sleepmode.resembles(text):
        return Heard("drop", "", "a sleep or wake phrase that changes nothing")
    if expecting_pin or pin.mentions_pin(text):
        return Heard("pin", text)
    if DISMISS.match(text):
        return Heard("dismiss", text)
    return Heard("model", text)


# ------------------------------------------------------------------- the tools, through Sommus's server


@dataclass
class ToolRunner:
    """Runs a tool the chat model asked for through the server (permission tiers, PIN, "on my Pro"), exactly like
    live mode. `brain` is a RemoteBrain (or a fake in tests)."""

    brain: Any
    in_class: Callable[[], bool] = lambda: False
    last_heard: str = ""
    addressed: str = ""  # said right after the wake word: meant for Sommus, never "overheard"
    last_spoke: float = float("-inf")
    locked: bool = False
    log: Callable[..., None] = lambda **_: None
    calls: list[str] = field(default_factory=list)

    def overheard(self, name: str) -> str | None:
        from sommus.brain.loop import level_unasked, overheard
        from sommus.interfaces.live import RECENT_REPLY_SECONDS

        if self.last_heard and self.last_heard == self.addressed:
            return None
        recent = time.monotonic() - self.last_spoke <= RECENT_REPLY_SECONDS
        if why := overheard(self.last_heard, self.in_class(), recent):
            return why
        if level_unasked(name, self.last_heard):
            return "the volume or brightness wasn't asked for"
        return None

    async def run(self, name: str, args: dict[str, Any]) -> str:
        from sommus.brain.loop import Notice, TextDelta
        from sommus.interfaces.live import LOCKED, SILENT, is_silent

        self.calls.append(name)
        if why := self.overheard(name):
            self.log(text=self.last_heard, tools=[name], outcome=f"ignored: overheard ({why})")
            return SILENT
        try:
            if name == "ask_sommus":
                parts: list[str] = []
                async with self.brain.lock:
                    async for event in self.brain.handle(args.get("request") or self.last_heard):
                        if isinstance(event, TextDelta):
                            parts.append(event.text)
                        elif isinstance(event, Notice):
                            parts.append(f" ({event.text})")
                gate = self.brain.gate
                locked, reply = gate.pending is not None and not gate.unlocked, "".join(parts).strip() or "Done."
                if is_silent(reply):
                    reply = SILENT
            else:
                result = await self.brain.call_tool(name, args, self.last_heard, model="sommus-talk")
                locked, reply = result.decision == "needs_pin", result.text
        except Exception as e:  # a failed tool is something to say, not a reason to end the conversation
            locked, reply = False, f"That failed: {type(e).__name__}: {e}"
        self.locked = locked
        return LOCKED if locked else reply


# ------------------------------------------------------------------- audio in and out (swappable)


class AudioSource:
    """Gives 16 kHz float32 mic chunks. `read` blocks up to `timeout` and returns None when there is nothing."""

    def read(self, timeout: float) -> np.ndarray | None:  # pragma: no cover - interface
        raise NotImplementedError


class AudioSink:
    """Plays 24 kHz float32 audio; `flush` stops at once (he interrupted); `speaking` while audio is queued."""

    def play(self, audio: np.ndarray) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def flush(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def speaking(self) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


class DuplexSource(AudioSource):
    def __init__(self, duplex):
        self.duplex = duplex

    def read(self, timeout: float) -> np.ndarray | None:
        import queue

        try:
            return self.duplex.mic.get(timeout=timeout)
        except queue.Empty:
            return None


class DuplexSink(AudioSink):
    """Plays through the same engine as the mic, so macOS removes Sommus's own voice from what the mic hears."""

    def __init__(self, duplex):
        self.duplex = duplex

    def play(self, audio: np.ndarray) -> None:
        self.duplex.enqueue(audio)

    def flush(self) -> None:
        self.duplex.flush()

    def speaking(self) -> bool:
        return self.duplex.speaking()


class FileSource(AudioSource):
    """A WAV said once after `lead` seconds of silence, then silence: for tests and `sommus talk --file`."""

    def __init__(
        self, audio: np.ndarray, lead: float = 0.5, tail: float = 30.0, on_start: Callable[[], None] | None = None
    ):
        silence = np.zeros(int(MIC_RATE * lead), dtype=np.float32)
        after = np.zeros(int(MIC_RATE * tail), dtype=np.float32)
        self.audio = np.concatenate([silence, audio.astype(np.float32), after])
        self.at = 0
        # The clock starts at the first read, when the pipeline is ready: started at construction, the Air's slower
        # model load meant the whole question had "played" before anyone listened (2026-12-01).
        self.started: float | None = None
        self.on_start = on_start

    def read(self, timeout: float) -> np.ndarray | None:
        if self.started is None:
            self.started = time.monotonic()
            if self.on_start is not None:
                self.on_start()
        if self.at >= len(self.audio):
            time.sleep(timeout)
            return None
        # real time: a chunk every 32 ms, like a microphone
        due = self.started + self.at / MIC_RATE
        if (wait := due - time.monotonic()) > 0:
            time.sleep(min(wait, timeout))
        chunk = self.audio[self.at : self.at + CHUNK]
        self.at += CHUNK
        return chunk if len(chunk) == CHUNK else np.pad(chunk, (0, CHUNK - len(chunk)))


class FileSink(AudioSink):
    def __init__(self):
        self.chunks: list[np.ndarray] = []
        self.first_at: float | None = None

    def play(self, audio: np.ndarray) -> None:
        if self.first_at is None:
            self.first_at = time.monotonic()
        self.chunks.append(audio)

    def flush(self) -> None:
        pass

    def speaking(self) -> bool:
        return False

    def audio(self) -> np.ndarray:
        return np.concatenate(self.chunks) if self.chunks else np.zeros(0, dtype=np.float32)


def to_int16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def from_int16(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


# ------------------------------------------------------------------- the pipeline (Pipecat)


def build(
    *,
    source: AudioSource,
    sink: AudioSink,
    runner: ToolRunner,
    gate: Gate,
    brain_spec: str = DEFAULT_BRAIN,
    ear_model: str = DEFAULT_EAR,
    mouth_model: str = DEFAULT_MOUTH,
    mouth_voice: str | None = None,
    mouth=None,
    system: str = "",
    declarations: list[dict[str, Any]] | None = None,
    wake: Callable[[np.ndarray], bool] | None = None,
    wake_phrases: Any = None,
    wake_transcribe: Callable[[np.ndarray], str] | None = None,
    on_heard: Callable[[Heard], Awaitable[str | None]] | None = None,
    show: Callable[[str], None] = print,
    log: Callable[..., None] = lambda **_: None,
    sleeper=None,
    fast_path: bool = False,
):
    """The whole voice pipeline, ready to run: returns (PipelineWorker, stop). Imports Pipecat only here, so the
    rest of Sommus (and the 1 GB server) never needs it."""
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        ErrorFrame,
        Frame,
        InputAudioRawFrame,
        InterruptionFrame,
        LLMMessagesAppendFrame,
        LLMTextFrame,
        OutputAudioRawFrame,
        StartFrame,
        TranscriptionFrame,
        TTSAudioRawFrame,
        TTSSpeakFrame,
        UserStartedSpeakingFrame,
        UserStoppedSpeakingFrame,
    )
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.worker import PipelineParams, PipelineWorker
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import (
        LLMContextAggregatorPair,
        LLMUserAggregatorParams,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
    from pipecat.services.llm_service import FunctionCallParams
    from pipecat.services.openai.llm import OpenAILLMService
    from pipecat.services.settings import STTSettings, TTSSettings
    from pipecat.services.stt_service import SegmentedSTTService
    from pipecat.services.tts_service import TTSService
    from pipecat.transports.base_input import BaseInputTransport
    from pipecat.transports.base_output import BaseOutputTransport
    from pipecat.transports.base_transport import TransportParams
    from pipecat.utils.time import time_now_iso8601

    from sommus.interfaces.live import moment_note

    params = TransportParams(
        audio_in_enabled=True,
        audio_in_sample_rate=MIC_RATE,
        audio_out_enabled=True,
        audio_out_sample_rate=OUT_RATE,
    )
    stop = threading.Event()
    timings: dict[str, float] = {}

    from sommus.interfaces import voice

    # Speech while the conversation is closed, for the wake phrases; Silero on torch, with the leak fixed.
    phrase_ear = voice.SpeechDetector(silence_seconds=0.6) if wake_phrases is not None else None

    class MicIn(BaseInputTransport):
        """Reads the source on a thread. While the conversation is closed, chunks go only to the wake word."""

        async def start(self, frame: StartFrame):
            await super().start(frame)
            self._loop = asyncio.get_running_loop()
            threading.Thread(target=self._read, name="sommus-talk-mic", daemon=True).start()
            await self.set_transport_ready(frame)

        def _push(self, chunk: np.ndarray) -> None:
            frame = InputAudioRawFrame(audio=to_int16(chunk), sample_rate=MIC_RATE, num_channels=1)
            asyncio.run_coroutine_threadsafe(self.push_audio_frame(frame), self._loop)

        def _read(self) -> None:
            while not stop.is_set():
                chunk = source.read(0.5)
                if chunk is None:
                    continue
                if not gate.is_open:
                    if wake is not None and wake(chunk):  # "Hey Jarvis": the wake-word model, instant
                        gate.open()
                        show("[wake]")
                        log(outcome="wake: wake-word model")
                        if phrase_ear is not None:
                            phrase_ear.reset()
                    elif phrase_ear is not None and (said := phrase_ear.feed(chunk)) is not None:
                        self._phrase_wake(said)
                    continue
                self._push(chunk)

        def _phrase_wake(self, said: np.ndarray) -> None:
            """ "Hey Sommus" (and the other [voice] wake_phrases): no wake-word model knows it yet, so, like live
            mode, each finished stretch of speech is transcribed on this Mac and checked. Nothing leaves the Mac.
            On a match, what followed the phrase goes to the model as text, so "Hey Sommus, volume 30" is one request.

            Whisper, live's ear, by default: voice.WAKE_WORDS lists how it mishears "Sommus" in his voice (134 of 137
            wake-ups on the Air, Nov 18 to 30). Parakeet heard it as "some of us" (2026-12-01)."""
            transcribe = wake_transcribe or (ear._transcribe if ear._model is not None else None)
            if transcribe is None or len(said) < MIC_RATE * 0.3:
                return
            try:
                text = _MLX.submit(transcribe, said).result()
            except Exception:
                return
            request = voice.heard_wake(text, wake_phrases)
            if request is None:
                return
            gate.open()
            show("[wake]")
            log(text=text, outcome="wake: phrase")
            asyncio.run_coroutine_threadsafe(screen_step.wake_request(request), self._loop)

    class SpeakerOut(BaseOutputTransport):
        """Hands audio to the sink a little ahead of real time, and empties it the moment he interrupts."""

        def __init__(self, p):
            super().__init__(p)
            self._ahead_until = 0.0

        async def start(self, frame: StartFrame):
            await super().start(frame)
            await self.set_transport_ready(frame)

        async def process_frame(self, frame: Frame, direction: FrameDirection):
            if isinstance(frame, InterruptionFrame):
                sink.flush()
                self._ahead_until = 0.0
            await super().process_frame(frame, direction)

        async def write_audio_frame(self, frame: OutputAudioRawFrame) -> bool:
            audio = from_int16(frame.audio)
            if "first_audio" not in timings and "stopped" in timings:
                timings["first_audio"] = time.monotonic()
                show(f"  [first audio {timings['first_audio'] - timings['stopped']:.2f} s after he stopped talking]")
            sink.play(audio)
            now = time.monotonic()
            self._ahead_until = max(self._ahead_until, now) + len(audio) / frame.sample_rate
            if (wait := self._ahead_until - now - AHEAD_SECONDS) > 0:
                await asyncio.sleep(wait)
            gate.touch()
            return True

    class ParakeetSTT(SegmentedSTTService):
        """Speech to text on the Mac with NVIDIA's Parakeet (MLX). Gets each finished stretch of speech."""

        def __init__(self, model_name: str, **kwargs):
            super().__init__(settings=STTSettings(model=model_name, language=None), **kwargs)
            self._name = model_name
            self._model = None

        @property
        def wants_wav_segments(self) -> bool:
            return False

        @property
        def segment_sample_rate(self) -> int:
            return MIC_RATE

        async def start(self, frame: StartFrame):
            await super().start(frame)
            if self._model is None:
                from parakeet_mlx import from_pretrained

                self._model = await on_mlx(from_pretrained, self._name)
                await on_mlx(self._transcribe, np.zeros(MIC_RATE, dtype=np.float32))  # warm up: compile once now

        def _transcribe(self, audio: np.ndarray) -> str:
            import mlx.core as mx
            from parakeet_mlx.audio import get_logmel

            mel = get_logmel(mx.array(audio), self._model.preprocessor_config)
            return self._model.generate(mel)[0].text.strip()

        async def run_stt(self, audio: bytes):
            samples = from_int16(audio)
            if len(samples) < MIC_RATE * 0.2:
                return
            try:
                text = await on_mlx(self._transcribe, samples)
            except Exception as e:
                yield ErrorFrame(error=f"Parakeet: {e}")
                return
            if text:
                yield TranscriptionFrame(text, self._user_id, time_now_iso8601())

    class WhisperSTT(SegmentedSTTService):
        """Speech to text on the Mac with Whisper (MLX), live mode's ear: it has heard his voice for months, and the
        wake check already loads the same model (mlx_whisper keeps one copy), so the ear costs no extra memory."""

        def __init__(self, model_name: str, **kwargs):
            super().__init__(settings=STTSettings(model=model_name, language=None), **kwargs)
            from sommus.interfaces.voice import Transcriber

            self._transcriber = Transcriber(model_name)
            self._model = None  # set once warm: the wake check waits for it

        @property
        def wants_wav_segments(self) -> bool:
            return False

        @property
        def segment_sample_rate(self) -> int:
            return MIC_RATE

        async def start(self, frame: StartFrame):
            await super().start(frame)
            if self._model is None:
                await on_mlx(self._transcriber.warm_up)
                self._model = self._transcriber

        def _transcribe(self, audio: np.ndarray) -> str:
            return self._transcriber.transcribe(audio).strip()

        async def run_stt(self, audio: bytes):
            samples = from_int16(audio)
            if len(samples) < MIC_RATE * 0.2:
                return
            try:
                text = await on_mlx(self._transcribe, samples)
            except Exception as e:
                yield ErrorFrame(error=f"Whisper: {e}")
                return
            if text:
                yield TranscriptionFrame(text, self._user_id, time_now_iso8601())

    class LocalTTS(TTSService):
        """Text to speech on the Mac with an mlx-audio model (Pocket TTS by default, Chatterbox works too), one
        sentence at a time, in the voice of a reference WAV (`[talk] voice`)."""

        def __init__(self, model_name: str, voice: str | None, **kwargs):
            super().__init__(push_start_frame=True, push_stop_frames=True, sample_rate=OUT_RATE,
                             settings=TTSSettings(model=model_name, voice=voice, language=None), **kwargs)  # fmt: skip
            self._name, self._voice, self._model = model_name, voice, None

        def can_generate_metrics(self) -> bool:
            return True

        async def start(self, frame: StartFrame):
            await super().start(frame)
            if self._model is None:
                from mlx_audio.tts.utils import load_model

                self._model = await on_mlx(load_model, self._name)
            await on_mlx(self._speak, "Ready.")  # warm up: the first sentence otherwise pays ~2 s of compiling

        def _speak(self, text: str) -> list[np.ndarray]:
            extra = {"ref_audio": self._voice} if self._voice else {}
            rate = int(getattr(self._model, "sample_rate", OUT_RATE) or OUT_RATE)
            out = []
            for r in self._model.generate(text=text, **extra):
                audio = np.asarray(r.audio, dtype=np.float32).reshape(-1)
                if rate != OUT_RATE:
                    from scipy.signal import resample_poly

                    audio = resample_poly(audio, OUT_RATE, rate).astype(np.float32)
                out.append(audio)
            return out

        async def run_tts(self, text: str, context_id: str):
            await self.start_tts_usage_metrics(text)
            try:
                for audio in await on_mlx(self._speak, text):
                    await self.stop_ttfb_metrics()
                    yield TTSAudioRawFrame(audio=to_int16(audio), sample_rate=OUT_RATE, num_channels=1,
                                           context_id=context_id)  # fmt: skip
            except Exception as e:
                yield ErrorFrame(error=f"{self._name}: {e}")

    class Screen(FrameProcessor):
        """Between the ear and the model: the PIN, the sleep phrase and "that's all" never reach the model."""

        async def process_frame(self, frame: Frame, direction: FrameDirection):
            await super().process_frame(frame, direction)
            if isinstance(frame, UserStartedSpeakingFrame):
                gate.touch()
            if isinstance(frame, UserStoppedSpeakingFrame):  # he stopped talking: the clock for "how fast" starts
                timings.clear()
                timings["stopped"] = time.monotonic()
            if isinstance(frame, TranscriptionFrame):
                fresh = gate.fresh
                if await self.heard_text(frame.text):
                    if fresh:  # the first request of a conversation carries the time (the instructions are old)
                        frame.text = moment_note() + frame.text
                    await self.push_frame(frame, direction)
                return
            await self.push_frame(frame, direction)

        async def wake_request(self, request: str) -> None:
            """What followed "Hey Sommus" in the same breath, already transcribed: straight to the model as text
            (after the same checks), instead of replaying the audio, which Pipecat's turn detection lost."""
            timings.clear()
            timings["stopped"] = time.monotonic()
            if not request:
                await self.push_frame(TTSSpeakFrame(pick_line("wake", WAKE_REPLIES)), FrameDirection.DOWNSTREAM)
                return
            fresh = gate.fresh
            if await self.heard_text(request):
                content = (moment_note() if fresh else "") + request
                append = LLMMessagesAppendFrame(messages=[{"role": "user", "content": content}], run_llm=True)
                await self.push_frame(append, FrameDirection.DOWNSTREAM)

        async def heard_text(self, text: str) -> bool:
            """True when `text` goes on to the model; the PIN, the sleep phrase and "that's all" are handled here."""
            timings["heard"] = time.monotonic()
            gate.touch()
            if sleeper is not None and sleeper.asleep:
                # Hard sleep: Parakeet heard it on this Mac; only the wake phrase does anything, nothing leaves.
                woke = sleeper.command(text, "talk") == "wake"
                log(outcome="woke from hard sleep" if woke else "hard asleep: ignored")
                if woke:
                    show("[awake]")
                    if not night_quiet():  # at night waking makes no sound: the screen line is the confirmation
                        await self.push_frame(TTSSpeakFrame("I'm back, sir."), FrameDirection.DOWNSTREAM)
                else:
                    gate.closing = True
                return False
            is_phrase = (lambda t: sleeper.which(t) == "sleep") if sleeper is not None else None
            heard = screen(text, expecting_pin=runner.locked or runner.brain.gate.expecting,
                           is_phrase=is_phrase)  # fmt: skip
            if heard.kind not in ("pin", "sleep"):
                show(f"you › {heard.text}")
            if heard.kind == "model":
                runner.last_heard = heard.text
                if gate.fresh:
                    runner.addressed, gate.fresh = heard.text, False
                if fast_path and (found := quick_match(heard.text)) is not None:
                    timings["fast_tool"] = time.monotonic()
                    result = await runner.run(found.tool, dict(found.args))
                    timings["fast_done"] = time.monotonic()
                    reply = fast_reply(found, result)
                    log(text=heard.text, tools=[found.tool], outcome="fast path: no model")
                    show(f"  → {found.tool}({', '.join(f'{k}={v!r}' for k, v in found.args.items())}) [fast path]")
                    if reply:
                        # the model still sees the exchange, so "a bit more" or "why?" afterwards makes sense
                        said = [{"role": "user", "content": heard.text}, {"role": "assistant", "content": reply}]
                        await self.push_frame(LLMMessagesAppendFrame(messages=said, run_llm=False),
                                              FrameDirection.DOWNSTREAM)  # fmt: skip
                        await self.push_frame(TTSSpeakFrame(reply), FrameDirection.DOWNSTREAM)
                    return False
                return True
            reply = await on_heard(heard) if on_heard is not None else None
            if heard.kind == "dismiss":
                gate.closing = True
            if reply and heard.kind in ("pin", "sleep") and night_quiet() and not unlocked_reply(reply):
                show(f"[{reply}]")  # night: a lockout or "going dark" line stays on the screen, not the speakers
            elif reply:
                await self.push_frame(TTSSpeakFrame(reply), FrameDirection.DOWNSTREAM)
            return False

    class Activity(FrameProcessor):
        """Keeps the conversation open while Sommus talks; notes when it last spoke (for the overheard filter)."""

        async def process_frame(self, frame: Frame, direction: FrameDirection):
            await super().process_frame(frame, direction)
            if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
                gate.touch()
                runner.last_spoke = time.monotonic()
            if isinstance(frame, LLMTextFrame) and "model_first" not in timings and "stopped" in timings:
                timings["model_first"] = time.monotonic()
            await self.push_frame(frame, direction)

    base_url, key_env, model = parse_brain(brain_spec)
    llm = OpenAILLMService(
        api_key=brain_key(key_env),
        base_url=base_url,
        settings=OpenAILLMService.Settings(model=model, system_instruction=system),
    )
    keep_signatures(llm._client.chat.completions)
    tts = LocalTTS(mouth_model, mouth_voice)
    tts._model = mouth  # loaded by run() first: see there

    async def handle_call(params: FunctionCallParams):
        name, args = params.function_name, dict(params.arguments or {})
        show(f"  → {name}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
        work = asyncio.ensure_future(runner.run(name, args))
        if name == "ask_sommus":
            done, _ = await asyncio.wait({work}, timeout=HOLD_SECONDS)
            if not done:  # a slow lookup gets a holding line, not silence
                await tts.queue_frame(TTSSpeakFrame(pick_line("hold", HOLDING_LINES)))
        reply = await work
        show(f"    {reply[:200]}")
        await params.result_callback({"result": reply})

    llm.register_function(None, handle_call)
    context = LLMContext(tools=tool_schemas(declarations or []))
    user_agg, assistant_agg = LLMContextAggregatorPair(
        context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer())
    )
    ear = WhisperSTT(ear_model) if "whisper" in ear_model else ParakeetSTT(ear_model)
    screen_step = Screen()
    pipeline = Pipeline(
        [
            MicIn(params),
            ear,
            screen_step,
            user_agg,
            llm,
            Activity(),
            tts,
            SpeakerOut(params),
            assistant_agg,
        ]
    )
    # Always on: Pipecat's default ends a pipeline after 5 quiet minutes, and gives the models 20 s to load (the
    # Air's first start downloads them, and loading alone took longer there, 2026-12-01).
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True),
        idle_timeout_secs=None,
        cancel_on_idle_timeout=False,
        start_timeout_secs=START_SECONDS,
    )
    worker.timings = timings  # for `--file` runs and logs

    @worker.event_handler("on_pipeline_error")
    async def on_pipeline_error(_worker, frame) -> None:
        """A failed brain call (free tiers return 503 when busy; the client already retried) is said out loud,
        never left as silence: the whole point over Gemini Live is that a hiccup doesn't end the conversation."""
        if getattr(frame, "processor", None) is llm and gate.is_open:
            log(outcome="brain error", error=str(getattr(frame, "error", ""))[:200])
            await tts.queue_frame(TTSSpeakFrame(BRAIN_SLIPPED))

    return worker, stop


# ------------------------------------------------------------------- `sommus talk`


def quiet_libraries() -> None:
    """Pipecat logs every frame at DEBUG and mlx-audio draws progress bars: keep the screen to the conversation."""
    import sys

    os.environ.setdefault("TQDM_DISABLE", "1")
    from loguru import logger

    logger.remove()
    logger.add(sys.stderr, level="WARNING")


def log_line(path: Path, **fields: Any) -> None:
    fields = {"at": datetime.now().isoformat(timespec="seconds"), "mode": "talk", **fields}
    with path.open("a") as f:
        f.write(json.dumps(fields) + "\n")


async def run(
    file: str | None = None,
    out: str | None = None,
    fake_tools: bool = False,
    as_live: bool = False,
    fast_path: bool | None = None,
) -> None:
    """`sommus talk`: the wake word, then a conversation with Sommus's own voice, until quiet or "that's all".
    `--file x.wav` says one recorded request instead of the mic and writes the reply to `--out` (no speaker).

    `as_live`: run in `sommus live`'s place on the always-on Mac (`sommus engine talk`), so it also does live's
    other jobs: serves the Mac's tools to the server, keeps the wrapper's heartbeat, follows hard sleep, and
    restarts itself past [live] memory_limit_mb."""
    from rich.console import Console

    from sommus import config
    from sommus.brain.store import Store
    from sommus.client import RemoteBrain, reachable

    console = Console()
    quiet_libraries()
    cfg = config.load()
    settings, live_settings = config.section("talk"), config.section("live")
    log_path = cfg.data_dir / "voice.log"

    def log(**fields: Any) -> None:
        log_line(log_path, **fields)

    if fake_tools:
        brain = FakeBrain()
        api_tools: list[dict[str, Any]] = FAKE_TOOLS
    else:
        if not reachable():
            raise SystemExit("Sommus's server isn't reachable: `sommus talk` uses its tools and brain.")
        brain = RemoteBrain(Store(cfg.data_dir / "sommus.db"))
        api_tools = await brain.api_tools()

    # The mouth loads first, while Hugging Face may still download: Whisper's warm-up switches the whole process to
    # offline once its own model is cached (voice.quiet_hugging_face), and on the Air that left Pocket TTS, not yet
    # downloaded, unable to load: replies of 0 s (2026-12-01).
    import mlx.core as mx
    from mlx_audio.tts.utils import load_model

    from sommus.interfaces.live import declarations, in_class

    # MLX keeps freed GPU buffers for reuse, and the ear and mouth together held ~4.3 GB at the peak on the 8 GB
    # Air (2026-12-01). A small cache hands them back; the models themselves are unchanged.
    mx.set_cache_limit(int(settings.get("mlx_cache_mb", 256)) * 1024 * 1024)
    mouth = await on_mlx(load_model, settings.get("mouth", DEFAULT_MOUTH))

    gate = Gate(idle_seconds=float(settings.get("idle_seconds", 20)))
    sleeper = None
    if as_live and not file:
        from sommus import sleepmode

        sleeper = sleepmode.Sleep(cfg.data_dir)
    runner = ToolRunner(brain, in_class=in_class, log=log)
    system = talk_instructions(cfg.name if hasattr(cfg, "name") else "Sommus", "Jashan",
                               persona=live_settings.get("persona", "butler"))  # fmt: skip

    async def on_heard(heard: Heard) -> str | None:
        if heard.kind == "pin":
            answer = await asyncio.to_thread(brain.gate.attempt, heard.text)
            runner.locked = False
            log(text="[PIN]", outcome="pin")
            return answer
        if heard.kind == "dismiss":
            log(text=heard.text, outcome="dismiss")
            return None
        if heard.kind == "sleep" and sleeper is not None:
            sleeper.command(heard.text, "talk")
            gate.closing = True
            log(text="[sleep phrase]", outcome="hard sleep")
            return "Going dark, sir."
        return None

    duplex = None
    wake = None
    wake_phrases = None
    whisper = None
    if file:
        import soundfile as sf

        audio, rate = sf.read(file, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if rate != MIC_RATE:
            from scipy.signal import resample_poly

            audio = resample_poly(audio, MIC_RATE, rate).astype(np.float32)
        source, sink = FileSource(audio, on_start=gate.open), FileSink()
        gate.idle_seconds = float(settings.get("file_seconds", 25))
    else:
        from sommus.interfaces.duplex import DuplexAudio
        from sommus.interfaces.wakeword import WakeWord

        voice_gain = float(config.section("voice").get("barge_in_mic_gain", 2.0))
        duplex = DuplexAudio(gain=voice_gain, beat_file=cfg.data_dir / "live.heartbeat" if as_live else None,
                             give_up_code=1 if as_live else 75)  # fmt: skip
        duplex.start()
        source, sink = DuplexSource(duplex), DuplexSink(duplex)
        voice_settings = config.section("voice")
        detector = WakeWord(cfg.data_dir / "models", voice_settings.get("wake_model", "hey_jarvis_v0.1.onnx"),
                            float(voice_settings.get("wake_threshold", 0.5)))  # fmt: skip
        detector.warm_up()

        def wake(chunk: np.ndarray) -> bool:
            if detector.feed(chunk):
                detector.reset()
                return True
            return False

        from sommus.interfaces.voice import wake_pattern

        wake_phrases = wake_pattern(voice_settings.get("wake_phrases", ["sommus", "hey sommus"]))
        from sommus.interfaces.voice import Transcriber

        whisper = Transcriber(voice_settings.get("stt_model", "mlx-community/whisper-small.en-mlx"))
        await on_mlx(whisper.warm_up)

    worker, stop = build(
        source=source,
        sink=sink,
        runner=runner,
        gate=gate,
        brain_spec=settings.get("brain", DEFAULT_BRAIN),
        ear_model=settings.get("ear", DEFAULT_EAR),
        mouth_model=settings.get("mouth", DEFAULT_MOUTH),
        mouth_voice=voice_path(cfg.data_dir, settings.get("voice")),
        mouth=mouth,
        system=system,
        declarations=declarations(api_tools),
        wake=wake,
        wake_phrases=wake_phrases,
        wake_transcribe=whisper.transcribe if whisper is not None else None,
        fast_path=bool(settings.get("fast_path", False)) if fast_path is None else fast_path,
        on_heard=on_heard,
        show=lambda line: console.print(line, markup=False, highlight=False),
        log=log,
        sleeper=sleeper,
    )
    extra_tasks: list[asyncio.Task] = []
    node_task = None
    if as_live and not file:
        from sommus import client as remote_brain
        from sommus import remote
        from sommus.interfaces import memguard

        node_task, node_note = remote.serve_in_background(cfg)
        console.print(f"[dim]{node_note}[/]")
        memguard.MemoryGuard(cfg.data_dir / "memory.log", float(settings.get("memory_limit_mb", 4500)),
                             busy=lambda: gate.is_open, name="sommus talk").start()  # fmt: skip

        async def follow_server_sleep() -> None:
            """A sleep said on Telegram silences this Mac within seconds, and ends an open conversation."""
            while True:
                asleep = await asyncio.to_thread(remote_brain.server_asleep)
                if asleep is not None and sleeper is not None:
                    if asleep and not sleeper.asleep and gate.is_open:
                        gate.closing = True
                    sleeper.mirror(asleep)
                await asyncio.sleep(5)

        extra_tasks.append(asyncio.create_task(follow_server_sleep()))

    from pipecat.workers.runner import WorkerRunner

    pipecat_runner = WorkerRunner(handle_sigint=not file)

    async def watch() -> None:
        while True:
            await asyncio.sleep(0.5)
            if gate.should_close(sink.speaking()):
                gate.close()
                console.print("[dim]  … listening for the wake word.[/]")
                log(outcome="closed")
                if file:
                    await pipecat_runner.cancel()
                    return

    ear = settings.get("ear", DEFAULT_EAR).split("/")[-1]
    mouth = settings.get("mouth", DEFAULT_MOUTH).split("/")[-1]
    console.print(f"[bold]Sommus talk[/] · ear {ear} · brain {settings.get('brain', DEFAULT_BRAIN)} · mouth {mouth}")
    watcher = asyncio.create_task(watch())
    try:
        await pipecat_runner.add_workers(worker)
        await pipecat_runner.run()
    finally:
        stop.set()
        watcher.cancel()
        for task in extra_tasks:
            task.cancel()
        if node_task is not None:
            await node_task.stop()
        if duplex is not None:
            duplex.stop()
        if hasattr(brain, "aclose"):
            await brain.aclose()
    if file and out:
        import soundfile as sf

        sf.write(out, sink.audio(), OUT_RATE)
        t = worker.timings
        summary = {k: round(v - t["stopped"], 2) for k, v in t.items() if k != "stopped"} if "stopped" in t else {}
        console.print(f"wrote {out} ({len(sink.audio()) / OUT_RATE:.1f} s of reply) · after he finished: {summary}")
        console.print(f"tools: {runner.calls or 'none'}")


# ------------------------------------------------------------------- `--fake-tools`: no server, nothing happens


FAKE_TOOLS = [
    {"name": "set_volume", "description": "Set the Mac's output volume (0-100).",
     "input_schema": {"type": "object", "properties": {"level": {"type": "integer"}}, "required": ["level"]}},
    {"name": "get_battery", "description": "The Mac's battery level.",
     "input_schema": {"type": "object", "properties": {}}},
]  # fmt: skip


class _FakeGate:
    pending = None
    unlocked = True
    expecting = False

    def attempt(self, text: str) -> str:
        return "Unlocked."


class FakeBrain:
    """Answers tool calls with canned text and changes nothing: for trying the pipeline without the server."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.gate = _FakeGate()

    async def handle(self, text: str, confirm=None):
        from sommus.brain.loop import TextDelta

        yield TextDelta(f"(test) Sommus would look that up: {text}")

    async def call_tool(self, name: str, args: dict, asked: str, model: str = ""):
        from sommus.client import RemoteResult

        return RemoteResult(f"(test) {name} ran with {args}", "allowed", False)
