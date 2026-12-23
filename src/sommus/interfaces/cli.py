"""Terminal interface: `sommus` chat · `check` setup · `tool` one tool · `eval` score the commands."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic
import numpy as np
from dotenv import load_dotenv
from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console
from rich.markup import escape

from sommus import config, evals
from sommus.brain import pin
from sommus.brain.loop import Answer, Brain, Notice, TextDelta, ToolFinished, ToolStarted, TurnDone
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy, Tier
from sommus.brain.store import Store

console = Console(highlight=False)


SLOW_TOOLS = {"ask_claude", "web_search"}


class PrivateHistory(FileHistory):
    """Up-arrow history, minus PINs: they'd otherwise sit in data/history in plain text."""

    def store_string(self, string: str) -> None:
        super().store_string(pin.redact(string))


TIER_STYLE = {
    Tier.READ: "green",
    Tier.REVERSIBLE: "cyan",
    Tier.DESTRUCTIVE: "yellow",
    Tier.ALWAYS_ASK: "magenta",
    Tier.BLOCKED: "red",
}

HELP = """[bold]/tools[/]  list tools and their permission tier
[bold]/candidates[/]  basic commands still costing money — the next fast-path additions
[bold]/cost[/]   today's commands and spend
[bold]/new[/]    start a fresh conversation
[bold]/lock[/]   lock personal actions again now (say or type the PIN to unlock)
[bold]/quit[/]   exit (or Ctrl+D)
Ctrl+C during a reply cancels it."""


def _format_args(args: dict[str, Any]) -> str:
    text = ", ".join(f"{k}={json.dumps(v)}" for k, v in args.items())
    return text if len(text) <= 80 else text[:77] + "..."


class TurnView:
    """Renders one turn's events and asks for confirmations."""

    def __init__(self, cfg: config.Config, session: PromptSession, speaker=None):
        self.cfg = cfg
        self.session = session
        self.speaker = speaker  # voice mode: replies are also spoken as they stream
        self.status = console.status(f"[dim]{cfg.name} is thinking…[/]", spinner="dots")
        self.mid_line = False
        self.said: list[str] = []  # the reply so far, to tell its echo from something new
        self.acted = False  # a tool that changes something has run: redoing the turn would do it twice
        self._tier: Tier | None = None

    def _break_line(self) -> None:
        self.status.stop()
        if self.mid_line:
            console.print()
            self.mid_line = False

    async def confirm(self, name: str, args: dict[str, Any]) -> bool:
        self._break_line()
        try:
            answer = await self.session.prompt_async(HTML(f"    <ansiyellow><b>Allow {name}?</b></ansiyellow> [y/N] "))
        except (KeyboardInterrupt, EOFError):
            return False
        return answer.strip().lower() in ("y", "yes")

    async def run(self, brain: Brain, text: str) -> None:
        if brain.lock.locked():
            console.print("[dim]  waiting for a Telegram command to finish…[/]")
        await brain.lock.acquire()
        self.status.start()
        said_wait = False
        try:
            async for event in brain.handle(text, self.confirm):
                match event:
                    case TextDelta(text=delta):
                        self.said.append(delta)
                        self.status.stop()
                        if not self.mid_line:
                            console.print(f"[bold magenta]{self.cfg.name.lower()} ›[/] ", end="")
                            self.mid_line = True
                        console.print(delta, end="", markup=False, soft_wrap=True)
                        if self.speaker:
                            self.speaker.feed(delta)
                    case ToolStarted(name=name, input=args, tier=tier):
                        self._tier = tier
                        self._break_line()
                        if self.speaker and name in SLOW_TOOLS and not said_wait and not brain.gate.needs_pin(name):
                            self.speaker.feed("One moment. ")  # these take 10–30 s; silence feels broken
                            said_wait = True
                        style = TIER_STYLE.get(tier, "red")
                        console.print(f"  [dim]→[/] [{style}]{name}[/][dim]({escape(_format_args(args))})[/]")
                    case ToolFinished(output=output, is_error=is_error, decision=decision):
                        if decision == "ran" and self._tier not in (Tier.READ, None):
                            self.acted = True
                        mark = (
                            "[green]✓[/]" if not is_error else "[yellow]✗[/]" if decision == "declined" else "[red]✗[/]"
                        )
                        console.print(f"    {mark} [dim]{escape(output)}[/]")
                        self.status.start()
                    case Notice(text=notice):
                        self._break_line()
                        console.print(f"[yellow]! {notice}[/]")
                    case TurnDone(usage=usage, cost_usd=cost, steps=steps):
                        self._break_line()
                        tokens = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
                        console.print(
                            f"[dim]  {steps} step{'s' * (steps != 1)} · {tokens:,} in "
                            f"({usage.cache_read_tokens:,} cached) · {usage.output_tokens:,} out · ${cost:.4f}[/]"
                        )
        finally:
            self._break_line()
            if self.speaker:
                self.speaker.flush()
            brain.lock.release()


async def chat() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]No API key.[/] Copy .env.example to .env, paste your key, then run [bold]sommus check[/].")
        return
    cfg = config.load()
    store = Store(cfg.data_dir / "sommus.db")
    session: PromptSession = PromptSession(history=PrivateHistory(str(cfg.data_dir / "history")))

    bot_task = None
    with console.status("[dim]Starting nodes…[/]"):
        hub = await NodeHub(cfg.nodes, Policy(cfg.overrides)).__aenter__()
    try:
        brain = Brain(cfg, hub, store)
        for name, why in hub.unreachable.items():
            console.print(f"[yellow]! Node '{name}' is unreachable — its tools are unavailable. {escape(why)}[/]")
        count, spent = store.cost_today()
        bot_task, telegram_note = await _start_telegram(cfg, brain, store)
        console.print(
            f"[bold magenta]{cfg.name}[/] [dim]· {cfg.model} · {len(hub.api_tools())} tools · "
            f"today {count} commands, ${spent:.2f}{telegram_note} · /help[/]"
        )
        loop = asyncio.get_running_loop()

        while True:
            try:
                with patch_stdout(raw=True):
                    text = (await session.prompt_async(HTML("<b>you ›</b> "))).strip()
            except KeyboardInterrupt:
                continue
            except EOFError:
                break
            if not text:
                continue
            if text.startswith("/"):
                if not handle_command(text, brain, hub, store):
                    break
                continue

            turn = asyncio.create_task(TurnView(cfg, session).run(brain, text))
            loop.add_signal_handler(signal.SIGINT, turn.cancel)
            try:
                await turn
            except asyncio.CancelledError:
                console.print("[yellow]! Cancelled.[/]")
            finally:
                loop.remove_signal_handler(signal.SIGINT)
    finally:
        if bot_task:
            bot_task.cancel()
        await hub.__aexit__(None, None, None)


MIN_MIC_INPUT = 85  # macOS input volume; Jashan's Mac was at 27, which only heard him up close


def raise_mic_input() -> int | None:
    """Turn the microphone up if macOS has it low. Returns the old level when it changed one."""
    try:
        now = subprocess.run(
            ["osascript", "-e", "input volume of (get volume settings)"], capture_output=True, text=True, timeout=5
        )
        level = int(now.stdout.strip())
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
    if level >= MIN_MIC_INPUT - 10 or level < 0:
        return None
    subprocess.run(["osascript", "-e", f"set volume input volume {MIN_MIC_INPUT}"], capture_output=True, timeout=5)
    return level


async def voice_chat() -> None:
    """Talk to Sommus hands-free: say "Hey Sommus", then just talk until the conversation ends.
    Typing works too, and Return wakes it without the wake phrase."""
    from sommus.interfaces import addressee, duplex, voice
    from sommus.interfaces.turn import SmartTurn

    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]No API key.[/] See [bold]sommus check[/].")
        return
    cfg = config.load()
    settings = config.section("voice")
    store = Store(cfg.data_dir / "sommus.db")
    session: PromptSession = PromptSession(history=PrivateHistory(str(cfg.data_dir / "history")))
    transcriber = voice.Transcriber(settings.get("stt_model", "mlx-community/whisper-small.en-mlx"))
    from sommus.interfaces import speaker as voice_id

    voiceprint = voice_id.Voiceprint.load(cfg.data_dir)  # None until `sommus voiceprint`: the PIN does it all
    if voiceprint is not None:  # load the model now, not on his first request
        asyncio.create_task(asyncio.to_thread(voice_id.embed, np.random.default_rng(0).normal(0, 0.01, 24000)))
    smart_turn = SmartTurn() if settings.get("smart_turn", True) else None
    detector = voice.SpeechDetector(
        silence_seconds=float(settings.get("silence_seconds", 0.7)),
        threshold=float(settings.get("vad_threshold", 0.5)),
        endpoint=smart_turn.complete if smart_turn else None,
        check_seconds=float(settings.get("turn_check_seconds", 0.4)),
        patience_seconds=float(settings.get("turn_patience_seconds", 1.6)),
    )
    heard_log = voice.VoiceLog(cfg.data_dir / "voice.log")
    wake = voice.wake_pattern(settings.get("wake_phrases", ["sommus", "hey sommus"]))
    awake_seconds = float(settings.get("awake_seconds", 30))
    # A reply that ends in a question is an invitation to answer: don't make him say the name again.
    awake_after_question = float(settings.get("awake_after_question", 90))

    bot_task = None
    with console.status("[dim]Starting nodes and loading the voice and speech recognition…[/]"):
        hub = await NodeHub(cfg.nodes, Policy(cfg.overrides)).__aenter__()
        engine = await _warm_voice(voice, settings)
        await asyncio.to_thread(transcriber.warm_up)
        await asyncio.to_thread(detector.probability, np.zeros(voice.CHUNK, dtype=np.float32))  # load the VAD
        if smart_turn:
            try:
                await asyncio.to_thread(smart_turn.warm_up)
            except Exception as e:  # not downloaded and offline: a fixed pause ends what he says instead
                console.print(f"[yellow]! Smart Turn unavailable ({escape(str(e))}) — using a fixed pause.[/]")
                detector.endpoint = None
    speaker = voice.Speaker(
        engine,
        on_error=lambda e: console.print(f"[red]! Voice error: {escape(str(e))}[/]"),
        say_as=settings.get("say_as", {}),
    )
    # Barge-in: talk over Sommus to stop it. Needs the echo-cancelling engine and a Kokoro voice
    # (macOS `say` plays outside the engine, so its echo can't be removed).
    engine_io = None
    if settings.get("barge_in", False) and isinstance(engine, voice.KokoroVoice):
        engine_io = duplex.DuplexAudio(gain=float(settings.get("barge_in_mic_gain", 2.0)))
        try:
            await asyncio.to_thread(engine_io.start)
            engine.output = engine_io
        except Exception as e:
            console.print(f"[yellow]! Barge-in unavailable ({escape(str(e))}) — Sommus can't be talked over.[/]")
            engine_io = None
    # With barge_in_needs_name, Sommus listens while it talks but only stops for its own name, so
    # a roommate's voice — or its own, coming back through the echo canceller — can't cut it off.
    needs_name = bool(settings.get("barge_in_needs_name", True))
    names_only = not (engine_io is not None and not needs_name)
    loop = asyncio.get_running_loop()
    heard: asyncio.Queue[tuple[np.ndarray, float, float | None]] = asyncio.Queue()
    state: dict[str, Any] = {"awake_until": 0.0, "deaf_until": 0.0, "busy": False, "held": None, "turn": None}
    hold_seconds = float(settings.get("hold_seconds", 2.0))

    def deaf() -> bool:  # runs on the listener thread; plain reads only
        now = time.monotonic()
        if engine_io is not None:  # echo-cancelled: keep listening while Sommus talks
            return now < state["deaf_until"]
        # Only just after the last word: he often answers the moment Sommus stops, and a closed
        # mic swallows the first syllables (a PIN came through as "day four").
        return state["busy"] or speaker.speaking or now < state["deaf_until"] or now < speaker.quiet_since + 0.2

    def chime(path: str) -> None:
        state["deaf_until"] = time.monotonic() + 0.6  # don't hear our own chime
        voice.chime(path)

    def wake_up() -> None:
        if time.monotonic() >= state["awake_until"]:
            chime(voice.CHIME_WAKE)
        state["awake_until"] = time.monotonic() + awake_seconds

    def fall_asleep() -> None:
        state["awake_until"] = 0.0
        chime(voice.CHIME_SLEEP)
        console.print("[dim]  … sleeping. Say “Hey Sommus” to wake me.[/]")

    def working() -> bool:
        turn = state["turn"]
        return turn is not None and not turn.done()

    def barge_in() -> None:  # cut off whatever Sommus is saying or doing
        work = state.get("work")
        if speaker.speaking or (work is not None and not work.done()):
            speaker.interrupt()
            if work is not None and not work.done():
                work.cancel()
            console.print("[dim]  (interrupted)[/]")

    listener = voice.Listener(
        detector,
        source=(lambda: (duplex.DuplexStream(engine_io), voice.SAMPLE_RATE)) if engine_io else None,
        on_speech=(lambda: loop.call_soon_threadsafe(barge_in)) if engine_io and not needs_name else None,
        # Read on the listener thread the moment the utterance ends, so the scores belong to this one.
        deliver=lambda audio: loop.call_soon_threadsafe(
            heard.put_nowait, (audio, detector.last_peak, detector.last_turn_score)
        ),
        deaf=deaf,
        device=settings.get("input_device"),
        on_error=lambda e: loop.call_soon_threadsafe(
            console.print, f"[red]! Microphone unavailable, still trying: {escape(str(e))}[/]"
        ),
    )

    async def run_turn(text: str, heard_in: float | None) -> None:
        """One request, run beside the microphone: the main loop keeps hearing, so "Sommus, stop" works."""
        state["busy"] = True
        speaker.first_word_at = None
        asked_at = time.monotonic()
        was_awake = time.monotonic() < state["awake_until"]
        view = TurnView(cfg, session, speaker)
        state["view"] = view
        state["asked"] = (text, time.monotonic()) if heard_in is not None else None
        work = asyncio.create_task(view.run(brain, text))
        state["work"] = work
        loop.add_signal_handler(signal.SIGINT, work.cancel)
        try:
            await work
        except asyncio.CancelledError:
            speaker.interrupt()
            console.print("[yellow]! Cancelled.[/]")
        except Exception as e:  # in a background task an error would otherwise vanish, and so would the reply
            speaker.interrupt()
            console.print(f"[red]! That turn failed: {escape(f'{type(e).__name__}: {e}')}[/]")
        finally:
            loop.remove_signal_handler(signal.SIGINT)
        await speaker.finished()
        state["busy"] = False
        if speaker.first_word_at and heard_in is not None:
            console.print(
                f"[dim]  first spoken word {speaker.first_word_at - asked_at + heard_in:.1f}s after you stopped[/]"
            )
        if heard_in is not None or was_awake:  # a typed request doesn't open the mic by itself
            # The follow-up window starts now, and runs longer when Sommus asked him something.
            asked = brain.last_reply().strip().endswith("?")
            state["awake_until"] = time.monotonic() + (awake_after_question if asked else awake_seconds)

    async def start_turn(text: str, heard_in: float | None) -> None:
        nonlocal prompt
        if working():  # a new request replaces the one in progress
            barge_in()
            with contextlib.suppress(asyncio.CancelledError):
                await state["turn"]
        if prompt is not None:  # hand Ctrl+C back to the turn: an open prompt would swallow it
            prompt.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await prompt
            prompt = None
        state["turn"] = asyncio.create_task(run_turn(text, heard_in))

    def follows_on(text: str) -> str | None:
        """The request this was said to finish, if it's the rest of it: "What's my schedule looking like?" …
        "For tomorrow." Said within a few seconds of the request, without the name, and not Sommus's own
        words coming back. These were dropped as room talk, and the first half got a confused answer."""
        asked, view = state.get("asked"), state.get("view")
        if not asked or voice.heard_wake(text, wake) is not None:
            return None
        request, at = asked
        if time.monotonic() - at > FOLLOW_ON_SECONDS:
            return None
        said = "".join(view.said) if view is not None else ""
        # Only while it's still working it out: once it's answering, talk without the name is the room or
        # its own echo, and the name is how to cut in (Jashan's rule).
        if len(said.split()) > HEADS_UP_WORDS or voice.echo_of(text, said):
            return None
        return request

    def vouch_for(logged: dict[str, Any]) -> None:
        """Voice ID: a request in his voice may use personal tools without the PIN. Anything else — someone
        else, or too short to tell — leaves only the PIN, so a roommate can't ride on his last request."""
        if voiceprint is None:
            return
        if logged.get("voice_match"):
            brain.gate.vouch()
        else:
            brain.gate.unvouch()

    def voice_note(logged: dict[str, Any]) -> str:
        match = logged.get("voice_match")
        return "" if voiceprint is None or match is None else (", your voice" if match else ", not your voice")

    async def act_on(text: str, seconds: float, heard_in: float, logged: dict[str, Any]) -> None:
        awake = time.monotonic() < state["awake_until"]
        mid_reply = speaker.speaking or working()
        earlier = follows_on(text) if mid_reply else None
        if earlier and settings.get("room_filter", True) and not pin.split_pin(text)[0]:
            context = f"(nothing yet: {cfg.user} just asked “{earlier}”)"
            if not await addressee.said_to_sommus(brain.client, cfg.user, context, text):
                earlier = None
        if earlier:
            view = state.get("view")
            if view is not None and view.acted:  # already did something: run this next, as its own request
                state["next"] = text
                heard_log.write(**logged, outcome="queued: follows the request, runs after it")
                console.print(f"[dim]  (next: “{escape(text)}”)[/]")
                return
            merged = f"{earlier} {text}"
            heard_log.write(**logged, outcome="run: the rest of the request just made")
            console.print(f"[bold]you ›[/] {escape(pin.redact(merged))} [dim](joined)[/]")
            vouch_for(logged)
            await start_turn(merged, heard_in)
            return
        kind, request = voice.route(text, wake, awake, mid_reply, names_only)
        outcome = kind
        if kind == voice.Route.IGNORE:
            outcome = "ignored: Sommus talking, no name" if mid_reply else "ignored: asleep, no wake phrase"
        elif kind == voice.Route.STOP:
            barge_in()
            state["awake_until"] = max(state["awake_until"], time.monotonic() + awake_seconds)
            console.print("[dim]  stopped. Listening…[/]")
        elif kind == voice.Route.WAKE:
            wake_up()
            console.print("[dim]  listening…[/]")
        elif kind == voice.Route.DISMISS:
            barge_in()
            fall_asleep()
        elif kind == voice.Route.CHECK:
            # Awake and no wake phrase: a follow-up, or talk to someone else in the room? PINs go
            # straight to the brain, never to the check.
            given, _ = pin.split_pin(text)
            if given is None and settings.get("room_filter", True):
                if not await addressee.said_to_sommus(brain.client, cfg.user, brain.last_reply(), text):
                    console.print(f"[dim]  (not for me: “{escape(text)}”)[/]")
                    kind, outcome = voice.Route.IGNORE, "ignored: room filter says not for Sommus"
            if kind == voice.Route.CHECK:
                kind = outcome = voice.Route.RUN
        heard_log.write(**logged, outcome=outcome)
        if kind != voice.Route.RUN:
            return
        if not awake:
            wake_up()
        console.print(
            f"[bold]you ›[/] {escape(pin.redact(request))} "
            f"[dim]({seconds:.1f}s of audio, understood in {heard_in:.2f}s{voice_note(logged)})[/]"
        )
        vouch_for(logged)
        await start_turn(request, heard_in)

    prompt: asyncio.Task | None = None
    try:
        brain = Brain(cfg, hub, store, voice=True)
        bot_task, telegram_note = await _start_telegram(cfg, brain, store)
        turn_note = " · Smart Turn" if detector.endpoint else ""
        console.print(
            f"[bold magenta]{cfg.name}[/] [dim]· voice · {escape(engine.label)}{turn_note}{telegram_note}[/]\n"
            "[dim]Always listening: say “Hey Sommus”, then just talk. “Sommus, stop” cuts it off. It sleeps again "
            "when the conversation goes quiet. Return wakes it, typing works, /quit exits.[/]"
        )
        if (raised := raise_mic_input()) is not None:
            console.print(f"[dim]Mic input was at {raised}%, turned up to {MIN_MIC_INPUT}% so it hears you "
                          "from across the room.[/]")  # fmt: skip
        speaker.feed(f"{cfg.name} is listening.")
        speaker.flush()
        await speaker.finished()
        listener.start()

        while True:
            busy = working()
            if prompt is None and not busy:
                prompt = asyncio.create_task(_prompt_line(session))
            listening = asyncio.create_task(heard.get())
            waits: set[asyncio.Task] = {listening}
            if prompt is not None:
                waits.add(prompt)
            if busy:
                waits.add(state["turn"])
            now = time.monotonic()
            deadlines = [state["awake_until"]] if now < state["awake_until"] and not busy else []
            if state["held"]:
                deadlines.append(state["held"][1])
            timeout = max(0.0, min(deadlines) - now) if deadlines else None
            done, _ = await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if listening not in done:
                listening.cancel()
            if busy and state["turn"] in done and (following := state.pop("next", None)):
                console.print(f"[bold]you ›[/] {escape(pin.redact(following))} [dim](said while it worked)[/]")
                await start_turn(following, 0.0)
            if not done:
                now = time.monotonic()
                if state["held"] and now >= state["held"][1]:
                    text, _, seconds, logged = state["held"]
                    if detector.buffer:  # still talking: that's the rest of the sentence arriving
                        state["held"] = (text, now + 0.5, seconds, logged)
                    else:  # nothing followed: it was the whole sentence after all
                        state["held"] = None
                        await act_on(text, seconds, 0.0, logged)
                elif state["awake_until"] and now >= state["awake_until"] and not working():
                    if detector.buffer:  # ...unless someone just started talking
                        state["awake_until"] = now + 1
                    else:
                        fall_asleep()
                continue

            if prompt is not None and prompt in done:
                finished, prompt = prompt, None
                try:
                    typed = finished.result()
                except EOFError:
                    break
                if typed == CTRL_C:
                    barge_in()
                elif (typed := typed.strip()).startswith("/"):
                    if not handle_command(typed, brain, hub, store):
                        break
                elif not typed:  # Return: wake without the wake phrase
                    wake_up()
                    console.print("[dim]  listening…[/]")
                else:
                    await start_turn(typed, None)

            if listening not in done:
                continue
            audio, peak, turn_score = listening.result()
            stt_started = time.monotonic()
            waiting_for_pin = bool(brain.gate.pending) and not brain.gate.unlocked
            if waiting_for_pin:  # stay awake while it's waiting: a fumbled PIN shouldn't end the turn
                state["awake_until"] = max(state["awake_until"], time.monotonic() + awake_seconds)
            text = await asyncio.to_thread(transcriber.transcribe, audio, "digits" if waiting_for_pin else None)
            if waiting_for_pin and not re.search(r"\d", text):
                text = await asyncio.to_thread(transcriber.transcribe, audio)  # not a PIN after all
                if not pin.spoken_digits(text, least=1):
                    console.print(f"[dim]  (that wasn't a PIN — heard “{escape(text)}”)[/]")
            heard_in = time.monotonic() - stt_started
            seconds = len(audio) / voice.SAMPLE_RATE
            logged = {
                "seconds": round(seconds, 2),
                "loudness_db": voice.loudness_db(audio),
                "speech_score": round(peak, 2),
                "turn_score": None if turn_score is None else round(turn_score, 2),
                "stt_seconds": round(heard_in, 2),
                "text": text,
            }
            if not text:
                heard_log.write(**logged, outcome="nothing: silence or a Whisper filler")
                continue
            if voiceprint is not None:  # ~0.1 s on the M1
                match, score = await asyncio.to_thread(voice_id.check, voiceprint, audio)
                logged["voice_match"], logged["voice_score"] = match, score
            if state["held"]:  # the rest of a sentence that stopped mid-thought
                earlier, _, earlier_seconds, _ = state["held"]
                text, seconds, state["held"] = f"{earlier} {text}", seconds + earlier_seconds, None
                logged["text"] = text
            if voice.sounds_unfinished(text):
                state["held"] = (text, time.monotonic() + hold_seconds, seconds, logged)
                heard_log.write(**logged, outcome="held: sounds unfinished, waiting for the rest")
                if time.monotonic() < state["awake_until"]:  # don't fall asleep while waiting for the rest
                    state["awake_until"] = max(state["awake_until"], state["held"][1] + 1)
                continue
            await act_on(text, seconds, heard_in, logged)
    finally:
        listener.stop()
        if working():
            barge_in()
            with contextlib.suppress(asyncio.CancelledError):
                await state["turn"]
        if engine_io is not None:
            engine_io.stop()
        if bot_task:
            bot_task.cancel()
        await speaker.close()
        await hub.__aexit__(None, None, None)


ENGINES = ("gemini", "talk")


def voice_engine(data_dir: Path) -> str:
    """Which voice `sommus live` runs: "gemini" (Gemini Live) or "talk" (Sommus's own ear, brain and mouth, the
    beta). `sommus engine talk` writes data/voice-engine on this Mac, so trying it never needs a commit."""
    try:
        chosen = (data_dir / "voice-engine").read_text().strip()
    except OSError:
        chosen = ""
    chosen = chosen or str(config.section("live").get("engine", "gemini"))
    return chosen if chosen in ENGINES else "gemini"


def set_engine(name: str | None, extra: list[str] | None = None) -> None:
    """`sommus engine [gemini|talk [voice]]`: show or switch the voice; a running `sommus live` restarts into it
    (~10 s). `sommus engine talk butler-female` also picks the own voice's speaker (assets/voices)."""
    import subprocess

    from sommus.interfaces import talk

    cfg = config.load()
    if not name:
        current = (cfg.data_dir / "talk-voice").read_text().strip() if (cfg.data_dir / "talk-voice").exists() else ""
        print(
            f"voice engine: {voice_engine(cfg.data_dir)} · own voice: {current or talk.DEFAULT_VOICE}"
            f"  (switch: sommus engine gemini | sommus engine talk [{'|'.join(talk.voices())}])"
        )
        return
    if name not in ENGINES:
        raise SystemExit(f"Unknown engine {name!r}: use one of {', '.join(ENGINES)}.")
    if name == "talk" and extra:
        if extra[0] not in talk.voices():
            raise SystemExit(f"Unknown voice {extra[0]!r}: use one of {', '.join(talk.voices())}.")
        (cfg.data_dir / "talk-voice").write_text(extra[0] + "\n")
    (cfg.data_dir / "voice-engine").write_text(name + "\n")
    restarted = False
    for pid in live_pids(subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)  # the wrapper (scripts/autostart.sh) starts it again in 5 s
            restarted = True
    print(f"voice engine: {name}" + ("; Sommus live is restarting into it (~10 s)." if restarted else "."))


def live_pids(ps_output: str) -> list[int]:
    """The running `sommus live` processes, from `ps -axo pid=,args=`. Not pgrep/pkill: on the Air they matched
    nothing from a shell started by Sommus itself, while ps listed the process (2026-12-01)."""
    found = []
    for line in ps_output.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid.isdigit() and args.strip().endswith("/.venv/bin/sommus live") and int(pid) != os.getpid():
            found.append(int(pid))
    return found


def keep_mac_awake() -> bool:
    """The always-on Mac must not idle-sleep. Both its power profiles say "sleep after 1 minute", and what had
    kept it up was the Claude app while sessions ran on it: once they ended, the Air slept twice in 6 minutes and
    Sommus went deaf (2026-12-01). `caffeinate -i -w <pid>` holds it awake (lid open, plugged in or not) and lets
    go when this process ends. [live] keep_awake = false turns it off."""
    if not config.section("live").get("keep_awake", True):
        return False
    try:
        subprocess.Popen(
            ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    return True


def watch_face(cfg: config.Config) -> None:
    """`[face] enabled`: keep an eye on whether he's at the Mac while live mode runs. In a daemon thread, so the
    camera goes off with the window; whatever goes wrong with it, live mode carries on."""
    if not config.section("face").get("enabled"):
        return

    def run() -> None:
        try:
            from sommus.nodes.camera import presence
            from sommus.nodes.camera.faces import FaceFinder
            from sommus.people import People

            people = People(cfg.data_dir / "people")
            me = people.find(cfg.user)
            if me is None or not people.samples(me, "face"):
                console.print("[dim]  Face: not learnt yet (`sommus face learn`), so the camera stays off.[/]")
                return
            seen = presence.Presence(people, presence.Pictures(cfg.data_dir / "faces"), cfg.user)
            webcam = int(config.section("face").get("webcam", 0))
            presence.watch(webcam, FaceFinder(cfg.data_dir / "models"), seen, cfg.data_dir / "presence.json")
        except Exception as e:
            console.print(f"[dim]  Face: the camera is off ({escape(f'{type(e).__name__}: {e}'[:120])}).[/]")

    threading.Thread(target=run, name="face", daemon=True).start()


async def live_chat() -> None:
    """Talk to Sommus through Gemini Live: say "Hey Sommus", then talk like you would to a person — interrupt
    it, change your mind mid-sentence. Sommus keeps the wake word, the tools, the PIN and the rules."""
    keep_mac_awake()
    if voice_engine(config.load().data_dir) == "talk":
        from sommus.interfaces import talk

        await talk.run(as_live=True)
        return
    from google import genai

    from sommus.interfaces import duplex, live, voice, wakeword

    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]No API key.[/] ask_sommus needs Claude — see [bold]sommus check[/].")
        return
    try:
        client = genai.Client(api_key=live.gemini_key())
    except RuntimeError as e:
        console.print(f"[red]{escape(str(e))}[/]")
        return
    cfg = config.load()
    settings, voice_settings = config.section("live"), config.section("voice")
    store = Store(cfg.data_dir / "sommus.db")
    session: PromptSession = PromptSession(history=PrivateHistory(str(cfg.data_dir / "history")))
    transcriber = voice.Transcriber(voice_settings.get("stt_model", "mlx-community/whisper-small.en-mlx"))
    detector = voice.SpeechDetector(silence_seconds=0.6, threshold=float(voice_settings.get("vad_threshold", 0.5)))
    wake = voice.wake_pattern(voice_settings.get("wake_phrases", ["sommus", "hey sommus"]))
    # The wake-word model hears "Hey Jarvis" from the sound; the Whisper check above still catches "Hey Sommus".
    wake_model = voice_settings.get("wake_model", wakeword.DEFAULT_MODEL)
    wake_word = (
        wakeword.WakeWord(cfg.data_dir / "models", wake_model, float(voice_settings.get("wake_threshold", 0.5)))
        if wake_model
        else None
    )
    heard_log = voice.VoiceLog(cfg.data_dir / "voice.log")
    model = settings.get("model", live.MODEL)
    voice_name = settings.get("voice", "Leda")
    awake_seconds = float(settings.get("awake_seconds", 30))
    sensitivity = settings.get("interrupt_sensitivity", "low")

    bot_task = None
    engine_io = duplex.DuplexAudio(
        gain=float(voice_settings.get("barge_in_mic_gain", 2.0)), beat_file=cfg.data_dir / "live.heartbeat"
    )
    from sommus import client as remote_brain
    from sommus import night, remote, sleepmode
    from sommus.brain import fastpath
    from sommus.brain.loop import NAMES
    from sommus.nodes.laptop import speak

    # Hard sleep (sleepmode.py): the server decides; this Mac keeps a copy of the flag so it stays quiet even if
    # the server can't be reached.
    sleeper = sleepmode.Sleep(cfg.data_dir)

    # One Sommus: when the always-on brain answers, live mode uses it (same conversation as the phone and
    # Telegram) and serves the Mac's tools to it from this same window. Otherwise it runs its own brain.
    use_server = config.role() != "server" and await asyncio.to_thread(remote_brain.reachable)
    hub = None
    node_task, node_note = (None, "")
    with console.status("[dim]Starting nodes, the microphone and the wake word…[/]"):
        if use_server:
            node_task, node_note = remote.serve_in_background(cfg)
        else:
            hub = await NodeHub(cfg.nodes, Policy(cfg.overrides)).__aenter__()
        await asyncio.to_thread(transcriber.warm_up)
        await asyncio.to_thread(detector.probability, np.zeros(voice.CHUNK, dtype=np.float32))
        if wake_word is not None:
            try:
                await asyncio.to_thread(wake_word.warm_up)
            except Exception as e:  # no download, broken model: Whisper still hears the wake phrase
                console.print(f"[yellow]! Wake-word model off ({escape(f'{type(e).__name__}: {e}'[:120])}).[/]")
                wake_word = None
        try:
            await asyncio.to_thread(engine_io.start)
        except Exception as e:
            console.print(f"[red]Live mode needs macOS echo cancellation, which didn't start ({escape(str(e))}).[/]")
            if hub is not None:
                await hub.__aexit__(None, None, None)
            if node_task is not None:
                await node_task.stop()
            return
    if use_server:
        brain = remote_brain.RemoteBrain(store)
        try:
            api_tools = await brain.api_tools()
        except Exception as e:
            console.print(f"[red]The always-on brain stopped answering ({escape(type(e).__name__)}). Try again.[/]")
            return
    else:
        brain = Brain(cfg, hub, store, relay=True)  # Gemini does the talking: Claude hands back plain results
        api_tools = hub.api_tools()
    from sommus.interfaces import speaker as voice_id

    voiceprint = voice_id.Voiceprint.load(cfg.data_dir)
    # Shadow mode (voicedb.py): quietly keep the voice embedding of each sentence said in a conversation, so a
    # voiceprint can be built from real live-mode audio later. It never touches the PIN or the gate.
    from sommus import voicedb

    collecting = config.section("voice_db")
    collector = None
    if collecting.get("collect", True):
        collector = voicedb.Collector(
            voicedb.VoiceDB(
                cfg.data_dir, bool(collecting.get("keep_clips", True)), int(collecting.get("max_clips", 200))
            ),
            reference=voicedb.parked_print(cfg.data_dir),
        )
    said: list[np.ndarray] = []  # his current sentence, kept on the Mac only for voice ID, then dropped
    quiet_chunks = 0

    checking: dict[str, asyncio.Task | None] = {"task": None}

    async def check_voice(audio: np.ndarray) -> None:
        """Voice ID for live mode: his last sentence vouches for the tool calls it leads to."""
        match, score = await asyncio.to_thread(voice_id.check, voiceprint, audio)
        if match:
            brain.gate.vouch()
        elif match is False:
            brain.gate.unvouch()
        log(text="", outcome="voice id", voice_match=match, voice_score=score)

    def start_check(audio: np.ndarray) -> None:
        checking["task"] = asyncio.create_task(check_voice(audio))

    async def settle() -> None:
        """A personal tool is about to run: finish deciding whose voice asked. If the sentence hasn't ended
        yet on this side (Gemini can act first), check what's been heard so far."""
        task = checking["task"]
        if (task is None or task.done()) and sum(map(len, said)) / voice_id.SAMPLE_RATE >= voice_id.MIN_SECONDS:
            start_check(np.concatenate(said))
            task = checking["task"]
        if task is not None:
            await task

    async def collect(audio: np.ndarray, label: str) -> None:
        """Store one sentence's voice embedding. Never lets a problem here reach the conversation."""
        if collector is None:
            return
        try:
            await asyncio.to_thread(collector.capture, audio, label)
        except Exception as e:
            log(text="", outcome=f"voice db: {type(e).__name__}")

    if collector is not None and voiceprint is None:
        asyncio.create_task(asyncio.to_thread(voice_id.embed, np.random.default_rng(0).normal(0, 0.01, 24000)))
    if voiceprint is not None:
        brain.gate.settle = settle
        # Load the model now: the first check otherwise takes seconds (torch + onnx) and loses the race.
        asyncio.create_task(asyncio.to_thread(voice_id.embed, np.random.default_rng(0).normal(0, 0.01, 24000)))

    tools = live.declarations(api_tools)

    def fresh_system() -> str:
        """Built for every session, not once at start: live runs for days, and the instructions hold the date and
        time ("When this conversation began it was ..."), whether it's night, and the diary's last day."""
        return live.instructions(
            cfg.name, cfg.user, settings.get("style", ""), settings.get("persona", "butler"),
            recent=" ".join(p for p in (live.recent_context(cfg.diary_path), state["said_first"]) if p),
        )  # fmt: skip

    loop = asyncio.get_running_loop()
    mic: asyncio.Queue[np.ndarray] = asyncio.Queue()
    reader = live.MicReader(engine_io, lambda chunk: loop.call_soon_threadsafe(mic.put_nowait, chunk))
    state: dict[str, Any] = {
        "mode": "asleep",
        "conversation": None,
        "context": None,
        "receiver": None,
        "pin_until": 0.0,
        "drops": 0,  # abrupt drops in a row: reconnect quietly a couple of times, then give up
        "opened_at": 0.0,
        "said_first": "",  # what Sommus had just said to him first, when that is what he's answering
        "local_reply_at": 0.0,  # local mode: when it last answered, and how many sentences in a row had no name
        "local_unnamed": 0,
        "local_until": 0.0,  # mode "local": Live is down, so Whisper + Claude + Kokoro carry the conversation
    }
    local_voice: dict[str, Any] = {"engine": None}

    async def answer_locally(request: str) -> None:
        """Failsafe: Gemini Live is down, so this one request is answered the local way (Claude through the
        brain, spoken by Kokoro on this Mac) instead of with silence. Only runs for something he just said."""
        from sommus.interfaces import voice as voice_module

        console.print("[dim]  Live is unavailable: answering this one with the local voice.[/]")
        state["local_busy"] = True  # the mic loop ignores everything while this speaks (or it answers itself)
        try:
            await _answer_locally(request, voice_module)
        finally:
            while not mic.empty():  # what the mic caught meanwhile is Sommus's own voice: drop it
                mic.get_nowait()
            detector.reset()
            state["local_busy"] = False

    async def _answer_locally(request: str, voice_module) -> None:

        async def allow(name: str, args: dict[str, Any]) -> bool:
            return True

        answer, notices = Answer(), ""
        try:
            async with brain.lock:
                async for event in brain.handle(request, allow):
                    answer.add(event)
                    if isinstance(event, Notice):
                        notices += f" ({event.text})"
            reply = (answer.text + notices).strip()
        except Exception:  # the network is down too, so nothing else can answer: say so, locally and plainly
            reply = "I can't reach the network right now."
        if not reply or live.is_silent(reply):
            return
        console.print(f"[bold magenta]sommus ›[/] {escape(reply)}")
        try:
            if local_voice["engine"] is None:
                local_voice["engine"] = voice_module.make_voice(voice_settings)
            engine = local_voice["engine"]
            audio = await asyncio.to_thread(
                engine.synthesize, voice.say_courses(reply, voice_settings.get("say_as", {}))
            )
            if isinstance(audio, np.ndarray):
                await asyncio.to_thread(engine_io.play, audio, threading.Event())
        except Exception as e:  # the text is on screen and in the log; a broken voice must not take Sommus down
            console.print(f"[yellow]! Local voice failed ({escape(f'{type(e).__name__}: {e}'[:120])}).[/]")
        state["local_reply_at"] = time.monotonic()  # when it finished talking: his time to answer starts here

    def go_local(reason: str) -> None:
        """Gemini Live failed (didn't connect, or dropped and couldn't resume): keep the conversation going on this
        Mac instead of going to sleep. In a week of logs (2026-11-23 to 29) 17 of 51 conversations hit a Live
        failure and the request was lost. The next wake word tries Live again."""
        now = time.monotonic()
        state.update(mode="local", local_until=now + awake_seconds, local_reply_at=now, local_unnamed=0)
        detector.reset()
        console.print(f"[yellow]  Live is down ({escape(reason[:80])}): this conversation uses the local voice.[/]")

    def show(line: str) -> None:
        console.print(line)

    def log(**fields: Any) -> None:
        heard_log.write(mode="live", **fields)

    def listen_for_pin() -> None:
        state["mode"], state["pin_until"] = "pin", time.monotonic() + live.PIN_SECONDS
        detector.reset()
        console.print("[dim]  (listening for your PIN here on the Mac — it isn't sent to Google)[/]")

    async def open_conversation(first: str | None = None, handle: str | None = None, spoken: bool = False) -> None:
        voice.chime(voice.CHIME_WAKE)
        live_session, failure = None, None
        for attempt in range(1, 4):
            # A handshake that times out is usually a network blip (it did on 2026-11-17 while the same key
            # connected in 0.2 s a few minutes later): try again before giving up. A rejected key or a used-up
            # quota won't get better by waiting, so those stop at once.
            try:
                context = client.aio.live.connect(
                    model=model, config=live.live_config(fresh_system(), tools, voice_name, sensitivity, handle)
                )
                live_session = await asyncio.wait_for(context.__aenter__(), 15)
                break
            except Exception as e:  # offline, quota used up, Google down
                failure = e
                if handle and ("not found" in str(e).lower() or "expired" in str(e).lower()):
                    handle = None  # the old session is gone (2026-11-18, error 1008): start a fresh one instead
                    continue
                blip = isinstance(e, (TimeoutError, OSError, ConnectionError)) or "handshake" in str(e).lower()
                if not blip or attempt == 3:
                    break
                await asyncio.sleep(0.7 * attempt)
        if live_session is None:
            console.print(
                f"[red]! Gemini Live didn't connect ({escape(f'{type(failure).__name__}: {failure}'[:200])}), "
                f"after {attempt} {'try' if attempt == 1 else 'tries'}. `sommus voice` works without it.[/]"
            )
            log(text="", outcome=f"live did not connect: {live.reason(failure)}")
            go_local(live.reason(failure))
            first = first or state.pop("unanswered", "")
            if first:
                log(text=first, outcome="local: answered without Live")
                await answer_locally(first)
                state["local_until"] = time.monotonic() + awake_seconds
            return
        detector.reset()  # its speech score carries state: start the live session's clean
        conversation = live.LiveConversation(
            live_session, brain, engine_io, show, log, listen_for_pin, on_phrase=phrase_heard
        )
        conversation.handle = handle
        engine_io.conversation_open = True  # echo cancellation stays on while Sommus talks (or it hears itself)
        state.update(mode="awake", conversation=conversation, context=context, opened_at=time.monotonic())
        state.pop("unanswered", None)  # Live is back: the resumed session carries the conversation itself
        state["receiver"] = asyncio.create_task(receive(conversation, context))
        if first:
            await conversation.send_text(first, spoken=spoken)
        console.print("[dim]  live — talk normally; it stops when you talk over it[/]")

    async def receive(conversation, context) -> None:
        dropped = None
        try:
            await conversation.receive()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            dropped = e
            if state["conversation"] is conversation:
                why = live.reason(e)
                console.print(f"[yellow]! Live connection dropped ({escape(why)}).[/]")
                log(text="", outcome=f"live dropped: {why}")
        if state["conversation"] is not conversation:
            return
        if time.monotonic() - state["opened_at"] > 60:
            state["drops"] = 0  # it ran for a while first: this is a fresh problem, not a loop
        handle = conversation.handle if conversation.going_away else None
        unanswered = conversation.exchange.heard_text if not conversation.exchange.said_text else ""
        if dropped is not None and conversation.handle and state["drops"] < 2:
            # An abrupt drop in the middle of a conversation: pick up where it was (session resumption), quietly,
            # instead of going to sleep and making him say the wake word again. Not after 2 in a row.
            state["drops"] += 1
            handle = conversation.handle
        if dropped is not None and not handle:
            # Dropped and nothing to resume: don't go to sleep on him mid-conversation.
            await close_conversation(quiet=True)
            go_local(live.reason(dropped))
            if unanswered:
                log(text=unanswered, outcome="local: answered after a Live drop")
                await answer_locally(unanswered)
                state["local_until"] = time.monotonic() + awake_seconds
            return
        await close_conversation(quiet=bool(handle))
        if handle:  # Google closes connections every ~10 minutes, or it dropped: carry on where it left off
            state["unanswered"] = unanswered if dropped is not None else ""  # if resuming fails, answer it locally
            await open_conversation(handle=handle)

    async def close_conversation(quiet: bool = False) -> None:
        conversation, context = state["conversation"], state["context"]
        engine_io.conversation_open = False
        state.update(mode="asleep", conversation=None, context=None)
        receiver = state.pop("receiver", None)
        if receiver is not None and receiver is not asyncio.current_task():
            receiver.cancel()
        if conversation is not None:
            await conversation.close()
        if context is not None:
            with contextlib.suppress(Exception):
                await context.__aexit__(None, None, None)
        detector.reset()
        if wake_word is not None:
            wake_word.reset()  # its history holds the last conversation's audio: start the next wait clean
        if not quiet:
            voice.chime(voice.CHIME_SLEEP)
            console.print("[dim]  … sleeping. Say “Hey Sommus” to wake me.[/]")

    async def heard_locally(audio: np.ndarray) -> None:
        """Local mode: Whisper on this Mac hears it, the brain answers, Kokoro says it."""
        text = await asyncio.to_thread(transcriber.transcribe, audio)
        if not text or await phrase_heard(text):
            return
        request = voice.heard_wake(text, wake)
        named = request is not None or bool(NAMES & set(fastpath.words(text)))
        request = text if request is None else request
        if len(request.split()) < 2:
            return  # a cough, "okay", the name alone: not a request
        since = time.monotonic() - state["local_reply_at"]
        if why := live.for_local_mode(text, named, live.in_class(), since, state["local_unnamed"]):
            log(text=f"[{len(text.split())} words, not kept]", outcome=f"ignored: local mode ({why})")
            return
        state["local_unnamed"] = 0 if named else state["local_unnamed"] + 1
        log(text=request, outcome="local: answered without Live")
        await answer_locally(request)
        state["local_until"] = time.monotonic() + awake_seconds

    async def heard_asleep(audio: np.ndarray) -> None:
        text = await asyncio.to_thread(transcriber.transcribe, audio)
        if not text:
            return
        if await phrase_heard(text):  # the sleep/wake phrase: not a request, never sent to Google
            return
        request = voice.heard_wake(text, wake)
        said = speak.announcer
        if request is None and live.answers_first_line(
            text, said.last_line, said.finished_at, time.monotonic(), live.in_class()
        ):
            log(text=text, outcome="wake: answering what Sommus said first")
            state["said_first"], said.last_line = live.said_first_note(said.last_line), ""
            try:
                await open_conversation(first=text, spoken=True)
            finally:
                state["said_first"] = ""
            return
        log(text=text, outcome="ignored: asleep, no wake phrase" if request is None else "wake")
        if request is not None:
            await open_conversation(first=request or None, spoken=True)

    async def heard_pin(audio: np.ndarray) -> None:
        conversation = state["conversation"]
        text = await asyncio.to_thread(transcriber.transcribe, audio, "digits")
        if text and await phrase_heard(text):
            return  # the sleep phrase said while a PIN was expected: it sleeps, and it isn't a wrong PIN
        answer = brain.gate.attempt(text) if text else None
        if answer is None or answer == "":
            return  # not digits, or the first part of a PIN said in pieces
        pending, brain.gate.pending = brain.gate.pending, None
        state["mode"] = "awake"
        log(text="[PIN]", outcome="pin: " + ("unlocked" if brain.gate.unlocked else "refused"))
        if brain.gate.unlocked:  # his voice, saying the right PIN: the surest sample there is
            asyncio.create_task(collect(audio, "pin_said"))
        if conversation is None:
            return
        if brain.gate.unlocked:
            brain.note_unlocked()
            await conversation.send_text(
                f"[Sommus: his PIN was accepted on the Mac; personal actions are unlocked for "
                f"{cfg.unlock_minutes:g} minutes. Now do what he asked: {pending or 'his last request'}]"
            )
        elif night.now_quiet():  # a wrong PIN or the lockout is never said out loud at night
            console.print(f"[dim]  {escape(answer)}[/]")
        else:
            await conversation.send_text(f"[Sommus: {answer} Tell him in a few words.]")

    async def phrase_heard(text: str, spoken: bool = True) -> str | None:
        """Is `text` the sleep phrase (awake) or the wake phrase (asleep)? Checked here first, so only a matching
        phrase is sent to the server; whatever else was overheard stays on this Mac. Returns "sleep", "wake" or None."""
        if not sleeper.enabled:
            return None
        if await asyncio.to_thread(sleeper.which, text) is None:
            digits_ok, similarity = sleeper.last
            if digits_ok:  # the code was said but the words were too far off: say so, without the words
                log(text="[phrase?]", outcome=f"hard sleep: digits matched, words only {similarity:.2f} alike")
            return None
        if use_server:
            answer = await asyncio.to_thread(remote_brain.sleep_command, text) or {}
            changed = answer.get("changed")
            if changed:
                sleeper.mirror(bool(answer.get("asleep")))
        else:
            changed = sleeper.command(text, "Mac")
        if changed:
            log(text="[phrase]", outcome=f"hard sleep: {changed}")
            console.print("[dim]  … sleeping.[/]" if changed == "sleep" else "[dim]  … awake.[/]")
            if spoken:
                voice.chime(voice.CHIME_SLEEP if changed == "sleep" else voice.CHIME_WAKE)
        return changed

    async def heard_hard_asleep(audio: np.ndarray) -> None:
        """Hard sleep still listens on this Mac, locally, for the wake phrase and nothing else: it is transcribed
        here, compared, and thrown away. Nothing is sent to Google or the server unless it is the phrase."""
        text = await asyncio.to_thread(transcriber.transcribe, audio)
        if text:
            await phrase_heard(text)

    async def follow_server_sleep() -> None:
        """Copy the server's hard-sleep state here, so a sleep said on Telegram silences this Mac within seconds."""
        while True:
            asleep = await asyncio.to_thread(remote_brain.server_asleep)
            if asleep is not None:
                sleeper.mirror(asleep)
            await asyncio.sleep(5)

    async def pump() -> None:
        """Every mic chunk goes one place: the wake-word check (asleep), Google (live), or the PIN check."""
        nonlocal quiet_chunks
        batch: list[np.ndarray] = []
        hard_asleep = False
        while True:
            chunk = await mic.get()
            if sleeper.asleep:  # hard sleep: hear nothing, send nothing anywhere, answer nothing
                if not hard_asleep:
                    hard_asleep = True
                    batch = []
                    if state["conversation"] is not None:
                        await close_conversation(quiet=True)
                    state["mode"], brain.gate.pending = "asleep", None
                    detector.reset()
                    if wake_word is not None:
                        wake_word.reset()
                if (utterance := detector.feed(chunk)) is not None:
                    await heard_hard_asleep(utterance)
                continue
            hard_asleep = False
            mode, conversation = state["mode"], state["conversation"]
            now = time.monotonic()
            if mode == "awake" and conversation is not None:
                batch.append(chunk)
                if len(batch) >= live.SEND_CHUNKS:
                    try:
                        await conversation.send_audio(batch)
                    except Exception:
                        pass  # the receiver notices the dropped connection and reports it
                    batch = []
                # His own voice keeps it awake. Gemini sends nothing back while he talks at length, and a long
                # explanation was taken for 30 s of quiet: it went to sleep mid-sentence (2026-09-28).
                talking = detector.probability(chunk) >= detector.threshold
                if talking:
                    conversation.last_activity = now
                if (voiceprint is not None or collector is not None) and not engine_io.speaking:
                    if talking or said:
                        said.append(chunk)
                        del said[:-300]  # the last ~10 s is plenty to tell whose voice it is
                    quiet_chunks = 0 if talking else quiet_chunks + 1
                    if said and quiet_chunks >= 12:  # ~0.4 s of quiet: the sentence is over
                        sentence = np.concatenate(said)
                        said.clear()
                        if voiceprint is not None:
                            start_check(sentence)
                        asyncio.create_task(collect(sentence, "pin" if brain.gate.unlocked else "live"))
                quiet_for = now - conversation.last_activity
                if (
                    not engine_io.speaking
                    and not conversation.tasks
                    and (conversation.dismissed or quiet_for > awake_seconds)
                ):
                    await close_conversation()
                continue
            batch = []
            if mode == "local":
                if state.get("local_busy"):
                    continue  # Sommus is speaking: its own voice isn't a request
                if now > state["local_until"]:
                    state["mode"] = "asleep"
                    detector.reset()
                    voice.chime(voice.CHIME_SLEEP)
                    console.print("[dim]  … sleeping. Say “Hey Sommus” to wake me (Live will be tried again).[/]")
                    continue
                if (utterance := detector.feed(chunk)) is not None:
                    await heard_locally(utterance)
                continue
            if mode == "asleep" and wake_word is not None and wake_word.feed(chunk):
                log(text="", outcome="wake: wake-word model", wake_score=round(wake_word.last_score, 3))
                detector.reset()  # the phrase itself isn't a request; what he says next goes to Gemini
                await open_conversation()
                continue
            utterance = detector.feed(chunk)
            if mode == "pin":
                if now > state["pin_until"]:
                    state["mode"], brain.gate.pending = "awake", None
                    if conversation is not None:
                        await conversation.send_text("[Sommus: no PIN was given, so it's still locked. Tell him.]")
                elif utterance is not None:
                    await heard_pin(utterance)
            elif utterance is not None:
                await heard_asleep(utterance)

    pumping = following = None
    try:
        if use_server:
            telegram_note = " · on the always-on brain" + (f" · {node_note}" if node_note else "")
        else:
            bot_task, telegram_note = await _start_telegram(cfg, brain, store)
            telegram_note += " · server unreachable: running on this Mac only"
        console.print(
            f"[bold magenta]{cfg.name}[/] [dim]· live · Gemini {escape(model)} · voice {escape(voice_name)}"
            f"{telegram_note}[/]\n[dim]Say “Hey Sommus”, then talk normally — interrupt it any time. Nothing goes "
            "to Google before the wake phrase, and PINs never do. Return wakes it, typing works, /quit exits.[/]"
        )
        if (raised := raise_mic_input()) is not None:
            console.print(f"[dim]Mic input was at {raised}%, turned up to {MIN_MIC_INPUT}%.[/]")
        reader.start()
        from sommus.interfaces import memguard

        memguard.MemoryGuard(
            cfg.data_dir / "memory.log",
            float(settings.get("memory_limit_mb", 3000)),
            busy=lambda: engine_io.conversation_open or engine_io.speaking,
        ).start()
        watch_face(cfg)
        pumping = asyncio.create_task(pump())
        following = asyncio.create_task(follow_server_sleep()) if use_server else None
        while True:
            typed = await _prompt_line(session)
            if typed == CTRL_C:
                engine_io.flush()
                continue
            typed = typed.strip()
            if typed.startswith("/"):
                if not handle_command(typed, brain, hub, store):
                    break
                continue
            # The phrase first: the wake phrase holds a PIN word and digits, and checked after the PIN it counted
            # as a wrong PIN, twice, then locked the PIN for 5 minutes (2026-12-15).
            if typed and await phrase_heard(typed, spoken=False):
                continue
            if sleeper.asleep:  # hard sleep: Return and typing do nothing either; only the wake phrase does
                continue
            if typed and sleepmode.resembles(typed):
                console.print("[dim]  (that's a sleep or wake phrase: nothing to change, so it went nowhere)[/]")
                continue
            given, _ = pin.split_pin(typed)
            if typed and given and brain.gate.claims(typed):
                answer = brain.gate.attempt(typed) or ""
                console.print(f"[dim]  {escape(answer)}[/]")
                if brain.gate.unlocked:
                    brain.note_unlocked()
                if brain.gate.unlocked and state["conversation"] is not None:
                    pending, brain.gate.pending = brain.gate.pending, None
                    state["mode"] = "awake"
                    await state["conversation"].send_text(
                        f"[Sommus: PIN accepted; personal actions unlocked. Now do: {pending or 'his last request'}]"
                    )
                continue
            if state["conversation"] is None:
                await open_conversation(first=typed or None)
            elif typed:
                await state["conversation"].send_text(typed)
    except EOFError:
        pass
    finally:
        if pumping is not None:
            pumping.cancel()
        if following is not None:
            following.cancel()
        reader.stop()
        if state["conversation"] is not None:
            await close_conversation(quiet=True)
        engine_io.stop()
        if bot_task:
            bot_task.cancel()
        if hub is not None:
            await hub.__aexit__(None, None, None)
        if node_task is not None:
            await node_task.stop()
        if use_server:
            await brain.aclose()


async def live_voices(names: list[str]) -> None:
    """Hear Gemini Live's voices, one after another, saying the same line in the configured style."""
    import sounddevice as sd
    from google import genai
    from google.genai import types

    from sommus.interfaces import live

    cfg = config.load()
    settings = config.section("live")
    client = genai.Client(api_key=live.gemini_key())
    line = VOICE_SAMPLE.format(user=cfg.user, name=cfg.name)
    style = settings.get("style", "")
    console.print(
        f"[dim]Current: {escape(settings.get('voice', 'Leda'))} · style: {escape(style or 'none')} · Ctrl+C stops[/]"
    )
    for name in names or list(live.VOICES):
        config_ = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction="Read aloud exactly what you're given, nothing else."
            + (f" Speak with {style}." if style else ""),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=name))
            ),
        )
        audio: list[np.ndarray] = []
        try:
            async with client.aio.live.connect(model=settings.get("model", live.MODEL), config=config_) as s:
                await s.send_realtime_input(text=line)
                async for message in s.receive():
                    content = message.server_content
                    if content and content.model_turn:
                        for part in content.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                audio.append(live.from_pcm16(part.inline_data.data))
                    if content and content.turn_complete:
                        break
        except Exception as e:
            console.print(f"[red]  {escape(name)}: {escape(str(e)[:120])}[/]")
            continue
        console.print(f"[bold]{escape(name)}[/] [dim]— {escape(live.VOICES.get(name, ''))}[/]")
        if audio:
            await asyncio.to_thread(sd.play, np.concatenate(audio), live.OUT_RATE, blocking=True)
    console.print('[dim]Pick one: config.toml → \\[live] voice = "…"; change the accent with style = "…"[/]')


CTRL_C = "\x03"
FOLLOW_ON_SECONDS = 6.0  # said this soon after a request, without the name, it's the rest of that request
HEADS_UP_WORDS = 5  # "On it." / "Checking that now." — more than this and Sommus is already answering


async def _prompt_line(session: PromptSession) -> str:
    """The typing line, run as a task beside the microphone. Ctrl+C comes back as a value: a
    KeyboardInterrupt raised inside a task would escape the event loop and end the session."""
    try:
        with patch_stdout(raw=True):
            return await session.prompt_async(HTML("<b>🎙  </b>"))
    except KeyboardInterrupt:
        return CTRL_C


async def _warm_voice(voice, settings: dict):
    """The configured voice, loaded. Falls back to macOS `say` rather than going silent."""
    try:
        engine = voice.make_voice(settings)
        await asyncio.to_thread(engine.warm_up)
        return engine
    except Exception as e:  # not downloaded and offline, bad voice name, broken install
        console.print(f"[yellow]! Couldn't load the voice ({escape(str(e))}) — using macOS say instead.[/]")
        return voice.SayVoice(settings.get("say_voice", "Samantha"), int(settings.get("say_rate", 190)))


VOICE_SAMPLE = "Hi {user}, I'm {name}. You're at 63%, about five hours left. Want me to lower the brightness?"
# The best-rated English Kokoro voices; `sommus voices am_adam bf_lily` plays any others.
VOICE_SHORTLIST = [
    "af_heart", "af_bella", "af_nicole", "af_sarah", "am_michael", "am_fenrir", "am_puck",
    "bf_emma", "bf_isabella", "bm_george", "bm_fable",
]  # fmt: skip


async def voices(names: list[str]) -> None:
    """Play Kokoro voices one after another, so the voice can be chosen by ear."""
    from threading import Event

    from sommus.interfaces import voice

    cfg = config.load()
    settings = {**config.section("voice"), "engine": "kokoro"}
    engine = voice.make_voice(settings)
    with console.status("[dim]Loading Kokoro (the first time downloads ~330 MB)…[/]"):
        await asyncio.to_thread(engine.warm_up)
    console.print(f"[dim]Current voice: {escape(engine.voice)} · speed {engine.speed} · Ctrl+C to stop[/]")
    sample = VOICE_SAMPLE.format(user=cfg.user, name=cfg.name)
    available = engine.english_voices()
    stop = Event()
    for name in names or VOICE_SHORTLIST:
        console.print(f"[bold]{escape(name)}[/]")
        if name not in available:
            console.print(f"[red]  ! No English voice called {escape(name)}.[/]")
            continue
        engine.voice = name
        audio = await asyncio.to_thread(engine.synthesize, sample)
        await asyncio.to_thread(engine.play, audio, stop)
        await asyncio.to_thread(engine.rest, stop)  # play it out fully before the next voice
    console.print(
        f"[dim]All English voices: {', '.join(available)}\n"
        "Hear any: sommus voices am_adam bf_lily …\n"
        'Pick one: config.toml → \\[voice] kokoro_voice = "…"  (speed = 1.1 talks a little faster)[/]'
    )


def make_voiceprint() -> None:
    """Learn Jashan's voice: he reads a few sentences, each becomes a voice embedding, and their average is
    the voiceprint (data/voiceprint.json, numbers only, never audio). Requests in his voice then skip the PIN."""
    from sommus.interfaces import speaker as voice_id
    from sommus.interfaces import voice

    cfg = config.load()
    settings = config.section("voice")
    lines = voice_id.ENROL_LINES
    console.print(
        f"[bold magenta]{cfg.name}[/] [dim]· voiceprint[/]\nRead each sentence after the chime, in your normal "
        f"voice, from where you usually sit. {len(lines)} sentences, about a minute. Nothing is recorded to disk "
        "but the voiceprint's numbers. Ctrl+C stops."
    )
    raise_mic_input()
    detector = voice.SpeechDetector(silence_seconds=0.9, threshold=float(settings.get("vad_threshold", 0.35)))
    samples: list[np.ndarray] = []
    stream, rate = voice.open_microphone(settings.get("input_device"))
    block = round(rate * voice.CHUNK_SECONDS)
    with stream:
        for i, line in enumerate(lines, 1):
            console.print(f"\n[bold]{i}/{len(lines)}[/]  [cyan]“{line}”[/]")
            time.sleep(0.4)
            voice.chime(voice.CHIME_WAKE)
            time.sleep(0.3)  # let the chime finish before listening, so it isn't part of the sample
            if stream.read_available:
                stream.read(stream.read_available)
            detector.reset()
            utterance, started = None, time.monotonic()
            while utterance is None and time.monotonic() - started < 15:
                audio, _ = stream.read(block)
                mono = audio[:, 0]
                if rate != voice.SAMPLE_RATE:
                    mono = np.interp(np.linspace(0, len(mono) - 1, voice.CHUNK), np.arange(len(mono)), mono)
                utterance = detector.feed(np.ascontiguousarray(mono, dtype=np.float32))
            embedding = voice_id.embed(utterance) if utterance is not None else None
            if embedding is None:
                console.print("[yellow]  didn't catch enough of that, skipping[/]")
                continue
            samples.append(embedding)
            console.print(f"[green]  ✓[/] [dim]{len(utterance) / voice.SAMPLE_RATE:.1f}s[/]")
    if len(samples) < 5:
        console.print(f"[red]Only {len(samples)} usable sentences; run it again somewhere quieter.[/]")
        return
    voiceprint = voice_id.Voiceprint.from_samples(samples)
    path = voiceprint.save(cfg.data_dir)
    own = [round(voiceprint.score(e), 2) for e in samples]
    console.print(
        f"\n[green]✓[/] Voiceprint saved ({path.relative_to(config.ROOT)}). Your sentences scored {own}; "
        f"it accepts {voiceprint.threshold:.2f} and up. Restart [bold]sommus voice[/] or [bold]sommus live[/]."
    )


FACE_HELP = "usage: sommus face learn | test | watch | status | forget"


def face(action: str | None, video: str | None = None) -> None:
    """Jashan's face, from this Mac's webcam (nodes/camera/presence.py). Run it in Terminal: macOS asks once whether
    Terminal may use the camera. `video`: a file instead of the webcam."""
    from sommus.nodes.camera import presence
    from sommus.people import People

    cfg = config.load()
    people, pictures = People(cfg.data_dir / "people"), presence.Pictures(cfg.data_dir / "faces")
    me = people.find(cfg.user)
    looks = len(people.samples(me, "face")) if me else 0
    if action == "status":
        console.print(f"{looks} looks at {cfg.user} learnt, {pictures.count()} pictures kept. ", end="")
        console.print(presence.read(cfg.data_dir / "presence.json"))
        return
    if action == "forget":
        people.forget_faces(cfg.user)
        console.print(f"[green]✓[/] Forgot {looks} looks and deleted {pictures.forget()} pictures.")
        return
    if action not in ("learn", "test", "watch"):
        console.print(FACE_HELP)
        return
    if action != "learn" and not looks:
        console.print("I don't know your face yet: run [bold]sommus face learn[/] first.")
        return
    try:
        from sommus.nodes.camera.faces import FaceFinder
        from sommus.nodes.camera.frames import frames

        finder = FaceFinder(cfg.data_dir / "models")
    except ImportError:
        console.print("The camera library isn't installed yet. This adds it (about 90 MB):")
        console.print(f'uv pip install --python "{sys.executable}" "opencv-python-headless>=4.10"', soft_wrap=True)
        return
    source = video or int(config.section("face").get("webcam", 0))
    try:
        if action == "learn":
            console.print(
                f"[bold magenta]{cfg.name}[/] [dim]· learning your face[/]\nAbout a minute, just you in view. It "
                "keeps numbers and small pictures of your face, in this Mac's data folder only. `sommus face forget` "
                "deletes them. Ctrl+C stops."
            )
            learn_face(cfg.user, people, pictures, frames(source, fps=6), finder)
        elif action == "test":
            console.print("Who I see, for 15 seconds. Move around, look away, come back.")
            test_face(people, frames(source, fps=2), finder)
        else:
            console.print("Watching. Ctrl+C stops, and the camera goes off.")
            presence.watch(
                source, finder, presence.Presence(people, pictures, cfg.user), cfg.data_dir / "presence.json",
                changed=lambda what, name: console.print(f"{datetime.now():%-I:%M:%S %p}  {name} {what}"),
            )  # fmt: skip
    except RuntimeError as e:
        console.print(
            f"[red]{escape(str(e))}[/] If macOS just asked about the camera, say yes and run this again. Otherwise: "
            "System Settings > Privacy & Security > Camera > Terminal."
        )


def learn_face(name: str, people, pictures, stream, finder) -> bool:
    from sommus.nodes.camera import presence

    looks = presence.learn(stream, finder, lambda line: console.print(line))
    if len(looks) < 8:
        console.print(f"[red]Only {len(looks)} good looks; nothing was changed.[/] Try again facing a window or lamp.")
        return False
    people.learn_faces(name, [look.vector for look in looks])
    for look in looks:
        pictures.keep(look, "learnt")
    vectors = np.stack([look.vector for look in looks])
    alike = vectors @ vectors.T - 2 * np.eye(len(looks))
    least, needed = float(alike.max(axis=1).min()), people.thresholds["face"]
    console.print(
        f"[green]✓[/] Learnt {len(looks)} looks. Each one matches another at {least:.2f} or better; it takes "
        f"{needed:.2f} to be called you."
    )
    if least < needed:
        console.print("[yellow]That's lower than I'd like. Run it once more in better light.[/]")
    return True


def test_face(people, stream, finder, seconds: float = 15) -> None:
    from sommus.nodes.camera.faces import GOOD

    seen: dict[str, int] = {}
    line = ""
    for t, frame in stream:
        if t > seconds:
            break
        said = []
        for look in finder(frame):
            if look.quality < GOOD:
                said.append("a face, too blurry or side on to tell")
                continue
            found = people.recognize(face=look.vector)
            who = found.person.name if found.known else "someone I don't know"
            seen[who] = seen.get(who, 0) + 1
            said.append(who)
        now = ", ".join(said) or "nobody"
        if now != line:
            console.print(f"{t:4.0f}s  {now}")
            line = now
    console.print("Clear looks: " + (", ".join(f"{who} {n}" for who, n in seen.items()) or "none"))


def set_pin() -> None:
    """Choose the PIN that unlocks personal actions. Typed hidden; only a salted hash is saved."""
    from getpass import getpass

    cfg = config.load()
    console.print(
        f"[dim]Personal actions ({len(cfg.pin_tools)} tools: email, messages, files, notes, shell, Claude Code) "
        f"stay locked until this PIN is said or typed, then unlock for {cfg.unlock_minutes:g} minutes.[/]"
    )
    first = getpass("New PIN (4–8 digits, hidden): ").strip()
    if getpass("Again: ").strip() != first:
        console.print("[red]Those didn't match — nothing changed.[/]")
        return
    try:
        pin.set_pin(cfg.data_dir, first)
    except ValueError as e:
        console.print(f"[red]{escape(str(e))}[/]")
        return
    console.print("[green]✓[/] PIN saved. Restart any running sommus for it to take effect.")


async def _start_telegram(cfg: config.Config, brain: Brain, store: Store):
    """Serve Telegram from this same session, sharing the brain and its conversation."""
    from sommus import service as background
    from sommus.interfaces import telegram as tg

    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        return None, ""
    if config.deploy().get("telegram") == "server" and config.role() != "server":
        return None, " · Telegram on the server"  # two pollers on one bot break both (409)
    if background.running_pid(cfg):
        return None, " · Telegram handled by the background service"
    try:
        token, allowed = tg.credentials()
        bot = tg.Bot(token, allowed, brain, store, cfg)
        await bot.whoami()
    except Exception as e:
        console.print(f"[yellow]! Telegram didn't start: {escape(str(e))}[/]")
        return None, ""

    def log(line: str) -> None:
        console.print(f"[dim]  telegram · {escape(line)}[/]")

    async def serve() -> None:
        try:
            await bot.run(log)
        except asyncio.CancelledError:
            pass
        except Exception as e:  # a background task's error is otherwise never shown
            console.print(f"[red]! Telegram stopped: {escape(f'{type(e).__name__}: {e}')} — restart sommus.[/]")
        finally:
            await bot.close()

    return asyncio.create_task(serve()), " · Telegram on"


def show_candidates(store: Store) -> None:
    """Basic commands that still went to the model — add these to brain/fastpath.py."""
    rows = store.fast_path_candidates()
    if not rows:
        console.print("[dim]No candidates yet — every single-tool request is already free.[/]")
        return
    console.print("[bold]Still paying for these basic commands[/] [dim](one tool, no reasoning needed):[/]")
    for tool, text, count, spent in rows:
        console.print(f"  [cyan]{tool:<18}[/] {count}× [dim]${spent:.4f}[/]  {escape(text[:70])}")
    console.print("[dim]Add their phrasings to src/sommus/brain/fastpath.py to make them $0.[/]")


def show_today() -> None:
    """Today's classes, what's next and what's due — no model, $0. Also writes data/today.json,
    which the morning brief reads instead of re-deriving the day from two calendars."""
    from sommus.brain import campus

    schedule = campus.Schedule.load(campus.schedule_path())
    now = datetime.now(schedule.zone)
    out = config.ROOT / "data" / "today.json"
    campus.write_today(schedule, now, out, campus.todo_path())
    console.print(campus.day_summary(schedule, now.date(), now))
    console.print(campus.due_summary(schedule, now))
    console.print(f"[dim]Wrote {out}[/]")


async def show_diary(action: str | None, words: list[str]) -> None:
    """`sommus diary`: the recent days and open follow-ups ($0). `sommus diary write`: write up the last 24
    hours now instead of waiting for the night (the cheap model, ~1¢). `sommus diary forget <words|date>`."""
    import anthropic

    from sommus.brain import diary

    cfg = config.load()
    if not cfg.diary_path:
        console.print("[red]No [memory] diary path in config.toml.[/]")
        return
    if action == "write":
        store = Store(cfg.data_dir / "sommus.db")
        clock = datetime.now()
        model = config.section("memory").get("diary_model", "claude-haiku-5-5")
        written = await diary.write_day(
            store,
            anthropic.AsyncAnthropic(),
            model,
            cfg.diary_path,
            cfg.memory_path,
            clock.date(),
            (clock - timedelta(days=1)).isoformat(timespec="seconds"),
            clock.isoformat(timespec="seconds"),
            cfg.name,
            cfg.user,
        )
        if written.entry:
            console.print(escape(written.entry.render()))
        for fact in written.facts:
            console.print(f"[green]+ fact[/] {escape(fact)}")
        console.print(f"[dim]${written.cost_usd:.4f} · {cfg.diary_path}[/]")
        return
    if action == "forget":
        try:
            console.print(diary.forget(cfg.diary_path, " ".join(words)))
        except Exception as e:
            console.print(f"[red]{escape(str(e))}[/]")
        return
    console.print(escape(diary.search(cfg.diary_path, " ".join([action or "", *words]).strip())))
    follow = diary.open_follow_ups(diary.entries(cfg.diary_path), datetime.now().date())
    if follow:
        console.print("\n[bold]Open follow-ups[/]")
        for _, f in follow:
            console.print(f"  - {escape(f.text)}")


def handle_command(text: str, brain: Brain, hub: NodeHub | None, store: Store) -> bool:
    """Returns False to exit."""
    command = text.split()[0].lower()
    if command in ("/quit", "/exit"):
        return False
    if command == "/new":
        brain.reset()
        console.print("[dim]Fresh conversation.[/]")
    elif command == "/tools" and hub is not None:
        for t in hub.tools:
            console.print(f"  [{TIER_STYLE[t.tier]}]{t.tier.value:<12}[/] {t.tool.name} [dim]({t.node})[/]")
    elif command == "/lock":
        brain.gate.lock()
        console.print("[dim]Personal actions locked.[/]")
    elif command == "/candidates":
        show_candidates(store)
    elif command == "/cost":
        budget = getattr(brain, "budget", None)
        console.print(f"[dim]{store.cost_summary(budget.monthly_usd if budget else 10.0)}[/]")
    else:
        console.print(HELP)
    return True


async def check() -> None:
    """Verify every piece of setup, without spending API tokens."""
    ok = True

    def report(passed: bool, label: str, detail: str = "") -> None:
        nonlocal ok
        ok &= passed
        mark = "[green]✓[/]" if passed else "[red]✗[/]"
        console.print(f"{mark} {label}" + (f" [dim]— {detail}[/]" if detail else ""))

    cfg = config.load()
    report(True, "config.toml", f"{cfg.name}, {cfg.model}, effort {cfg.effort}")

    if not os.environ.get("ANTHROPIC_API_KEY"):
        report(False, "API key", "ANTHROPIC_API_KEY is not set — copy .env.example to .env and paste your key")
    else:
        try:
            model = await anthropic.AsyncAnthropic().models.retrieve(cfg.model)
            report(True, "API key", f"works, {model.display_name} available")
        except anthropic.AuthenticationError:
            report(False, "API key", "rejected by the API — create a new key in the Console")
        except anthropic.APIError as e:
            report(False, "API key", f"couldn't verify: {e}")

    try:
        async with NodeHub(cfg.nodes, Policy(cfg.overrides)) as hub:
            tiers = {tier: sum(t.tier is tier for t in hub.tools) for tier in Tier}
            report(
                True, "Nodes", f"{len(hub.tools)} tools — " + ", ".join(f"{n} {t.value}" for t, n in tiers.items() if n)
            )
            for name, why in hub.unreachable.items():
                report(False, f"Node '{name}' unreachable", why)
            for name in ("get_battery", "get_volume"):
                result = await hub.call(name, {})
                report(not result.is_error, name, result.text)
    except Exception as e:
        report(False, "Nodes", f"failed to start: {e}")

    from sommus.nodes.gmail import mail

    if not mail.configured():
        report(False, "Gmail", "set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env — see the README")
    else:
        try:
            with mail.imap():
                pass
            report(True, "Gmail", f"connected as {os.environ['GMAIL_ADDRESS']}")
        except mail.MailError as e:
            report(False, "Gmail", str(e))

    from sommus.nodes.laptop import macos

    report(
        macos.can_post_events(),
        "Accessibility permission",
        "granted" if macos.can_post_events() else "needed for media keys and lock_screen — see README",
    )
    console.print("\n[bold green]Ready.[/] Run [bold]sommus[/]." if ok else "\n[bold red]Fix the ✗ items above.[/]")


def _parse_tool_args(pairs: list[str]) -> dict[str, Any]:
    """`level=20 name=Spotify` → {"level": 20, "name": "Spotify"}. Values are JSON when they parse as JSON."""
    args = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"Arguments look like key=value, got '{pair}'.")
        try:
            args[key] = json.loads(value)
        except json.JSONDecodeError:
            args[key] = value
    return args


async def run_tool(name: str | None, pairs: list[str]) -> None:
    """Call a tool directly, no AI involved. For testing nodes without an API key."""
    cfg = config.load()
    async with NodeHub(cfg.nodes, Policy(cfg.overrides)) as hub:
        if name is None:
            for t in hub.tools:
                params = ", ".join(t.tool.input_schema.get("properties", {}))
                console.print(
                    f"  [{TIER_STYLE[t.tier]}]{t.tool.name}[/]({params}) [dim]— {t.tool.description.splitlines()[0]}[/]"
                )
            console.print("\n[dim]Run one: sommus tool set_volume level=20[/]")
            return
        result = await hub.call(name, _parse_tool_args(pairs))
        console.print(f"{'[red]✗' if result.is_error else '[green]✓'}[/] {escape(result.text)}")


async def run_eval(live: bool, only: str | None) -> None:
    """Score Sommus against evals/commands.toml."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]No API key.[/] The eval calls the model — see [bold]sommus check[/].")
        return
    cfg = config.load()
    cases = [c for c in evals.load_cases() if only is None or only.lower() in c.text.lower()]
    if not cases:
        console.print("[red]No matching commands in evals/commands.toml.[/]")
        return

    console.print(
        f"[bold]{len(cases)} commands[/] · {cfg.model}, effort {cfg.effort} · "
        + ("[red]LIVE — tools really run[/]" if live else "[dim]read tools run, others simulated[/]")
    )
    store = Store(cfg.data_dir / "sommus.db")
    results = []
    async with NodeHub(cfg.nodes, Policy(cfg.overrides)) as real_hub:
        hub = real_hub if live else evals.SimulatingHub(real_hub)
        for i, case in enumerate(cases, 1):
            with console.status(f"[dim]{i}/{len(cases)} {case.text}[/]"):
                result = await evals.run_case(cfg, hub, store, case)
            results.append(result)
            mark = "[green]PASS[/]" if result.passed else "[red]FAIL[/]"
            console.print(f"{mark} [bold]{escape(case.text)}[/]")
            console.print(f"     [dim]called {', '.join(result.called) or '(nothing)'}[/]")
            if result.missing:
                console.print(f"     [red]missing {', '.join(result.missing)}[/]")
            if result.extra:
                console.print(f"     [yellow]extra {', '.join(result.extra)}[/]")
            for notice in result.notices:
                console.print(f"     [yellow]! {escape(notice)}[/]")
            console.print(f"     [dim]{escape(result.reply.strip()[:100])}[/]")
            console.print(f"     [dim]{result.seconds:.1f}s · ${result.cost_usd:.4f}[/]")

    passed = sum(r.passed for r in results)
    cost = sum(r.cost_usd for r in results)
    seconds = sum(r.seconds for r in results) / len(results)
    style = "green" if passed / len(results) >= 0.9 else "yellow" if passed / len(results) >= 0.7 else "red"
    console.print(
        f"\n[bold {style}]{passed}/{len(results)} passed[/] · ${cost:.4f} total, "
        f"${cost / len(results):.4f} per command · {seconds:.1f}s average"
    )
    console.print(f"[dim]Saved to {evals.save(results, live, cfg)}[/]")


async def telegram() -> None:
    """Run Sommus as a Telegram bot until Ctrl+C."""
    from sommus.interfaces import telegram as bot

    if not os.environ.get("ANTHROPIC_API_KEY"):
        console.print("[red]No API key.[/] See [bold]sommus check[/].")
        return
    cfg = config.load()

    def log(line: str) -> None:
        console.print(f"[dim]{datetime.now():%H:%M:%S}[/] {escape(line)}")

    console.print(f"[bold magenta]{cfg.name}[/] [dim]on Telegram · {cfg.model} · Ctrl+C to stop[/]")
    try:
        await bot.serve(cfg, log)
    except bot.TelegramError as e:
        console.print(f"[red]{escape(str(e))}[/]")


def _chrome_js_check() -> str:
    from sommus.nodes.laptop import browser

    web_tabs = [tab for tab in browser.list_tabs() if tab.url.startswith(("http://", "https://"))]
    if not web_tabs:
        raise RuntimeError("open any website in Chrome, then run this again")
    # Sleeping (Memory Saver) tabs never answer, so one live tab is enough to prove the setting is on.
    for tab in web_tabs:
        try:
            browser._script(f'execute tab {tab.index} of window {tab.window} javascript "1+1"', timeout=4)
            return "on"
        except Exception as e:
            if "turned off" in str(e):
                raise RuntimeError("off — in Chrome: View → Developer → Allow JavaScript from Apple Events") from e
    raise RuntimeError("no tab answered — open or reload any website in Chrome and retry")


async def permissions() -> None:
    """Trigger every macOS permission prompt at once, while you're here to click Allow."""
    from sommus.nodes.laptop import apps, browser, macos

    console.print("[bold]Warming up macOS permissions.[/] Click [bold]OK / Allow[/] on each prompt.\n")
    checks = [
        ("Accessibility (keys, typing, clicking)", lambda: "granted" if macos.can_post_events() else None),
        ("Screen Recording (screenshots)", lambda: f"{macos.screenshot()[1]}px wide"),
        ("Contacts", lambda: f"{len(apps.contacts())} contacts"),
        ("Reminders", lambda: f"{len(apps.list_reminders(3))} open reminders"),
        ("Chrome", lambda: f"{len(browser.list_tabs())} tabs"),
        ("Chrome JavaScript (reading pages)", _chrome_js_check),
        ("Messages", lambda: macos._osascript('tell application "Messages" to get name', timeout=20) or "ready"),
    ]
    missing = []
    for label, check in checks:
        try:
            result = check()
        except Exception as e:
            result, detail = None, str(e).split(".")[0]
        else:
            detail = ""
        if result:
            console.print(f"[green]✓[/] {label} [dim]— {escape(str(result))}[/]")
        else:
            missing.append(label)
            console.print(f"[red]✗[/] {label} [dim]— {escape(detail or 'not granted')}[/]")
    if missing:
        console.print(
            "\n[yellow]Still missing:[/] " + ", ".join(missing) + "\n[dim]Accessibility and Screen Recording "
            "are granted in System Settings → Privacy & Security (add Terminal, then restart it). "
            "The rest prompt on use — run this again to retry.[/]"
        )
    else:
        console.print("\n[bold green]All set.[/] Sommus won't ask again, including when running in the background.")


async def service(action: str) -> None:
    """Keep the Telegram bot running after the terminal closes."""
    from sommus import service as background

    cfg = config.load()
    if action == "start":
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            console.print("[red]No TELEGRAM_BOT_TOKEN in .env.[/]")
            return
        try:
            pid, log = background.start(cfg)
        except RuntimeError as e:
            console.print(f"[red]{escape(str(e))}[/]")
            return
        console.print(f"[green]✓[/] Running in the background [dim](pid {pid}) — log: {log}[/]")
        console.print("[dim]Close this window whenever. Stop it with: sommus-service stop[/]")
    elif action == "stop":
        pid = background.stop(cfg)
        console.print(f"[green]✓[/] Stopped (pid {pid})." if pid else "[dim]Not running.[/]")
    else:
        pid = background.running_pid(cfg)
        console.print(f"[green]●[/] Running (pid {pid})." if pid else "[dim]○ Not running.[/]")
        console.print(f"[dim]{escape(background.tail(cfg, 12))}[/]")
        from sommus import sleepmode

        sleep = sleepmode.Sleep(cfg.data_dir)  # this Mac's copy of the flag, mirrored from the server
        if sleep.asleep:
            since = sleepmode.asleep_for(sleep.since, datetime.now())
            console.print(f"[yellow]☾[/] Hard sleep is on {escape(since)}. Only the wake phrase ends it.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="sommus")
    parser.add_argument(
        "command",
        nargs="?",
        choices=[
            "chat",
            "check",
            "tool",
            "eval",
            "telegram",
            "permissions",
            "start",
            "stop",
            "status",
            "voice",
            "voices",
            "pin",
            "today",
            "stats",
            "export-training",
            "model-nightly",
            "live",
            "serve",
            "node",
            "voiceprint",
            "face",
            "diary",
            "ui",
            "sleep-hash",
            "voice-db",
            "talk",
            "engine",
        ],
        default="chat",
    )
    parser.add_argument("tool_name", nargs="?", help="with `tool`: the tool to run · with `voices`: a voice to hear")
    parser.add_argument("tool_args", nargs="*", help="with `tool`: key=value arguments · with `voices`: more voices")
    parser.add_argument("--live", action="store_true", help="with `eval`: really run every tool")
    parser.add_argument(
        "--train-only", action="store_true", help="with `model-nightly`: skip export and synthetic data"
    )
    parser.add_argument("--only", help="with `eval`: only commands containing this text")
    parser.add_argument("--gemini", action="store_true", help="with `voices`: hear Gemini Live's voices instead")
    parser.add_argument("--file", help="with `talk`: say this WAV instead of using the mic · with `face`: a video file")
    parser.add_argument("--out", help="with `talk --file`: write the spoken reply here")
    parser.add_argument("--fake-tools", action="store_true", help="with `talk`: no server; tools only pretend")
    parser.add_argument("--fast-path", action="store_true", help="with `talk`: quick tools skip the model")
    args = parser.parse_args()
    load_dotenv(config.ROOT / ".env")
    commands = {
        "chat": chat,
        "check": check,
        "telegram": telegram,
        "permissions": permissions,
        "voice": voice_chat,
        "live": live_chat,
    }
    try:
        if args.command == "tool":
            asyncio.run(run_tool(args.tool_name, args.tool_args))
        elif args.command == "talk":
            from sommus.interfaces import talk

            asyncio.run(talk.run(args.file, args.out, args.fake_tools, fast_path=args.fast_path or None))
        elif args.command == "engine":
            set_engine(args.tool_name, args.tool_args)
        elif args.command == "eval" and args.tool_name == "attention":
            from sommus import attention  # free: plain rules against evals/attention.toml, no model

            print(attention.run_eval().report())
        elif args.command == "eval":
            asyncio.run(run_eval(args.live, args.only))
        elif args.command == "pin":
            set_pin()
        elif args.command == "voiceprint":
            make_voiceprint()
        elif args.command == "face":
            face(args.tool_name, args.file)
        elif args.command == "today":
            show_today()
        elif args.command == "diary":
            asyncio.run(show_diary(args.tool_name, args.tool_args))
        elif args.command == "export-training":
            from sommus import training

            target = config.ROOT / "data" / "training" / "requests.jsonl"
            count = training.write(config.ROOT / "data" / "sommus.db", target)
            console.print(f"Wrote {count} requests to {target.relative_to(config.ROOT)} (stays on this machine)")
        elif args.command == "model-nightly":
            from sommus.modeltrain import nightly

            print(nightly.run_from_config(train_only=args.train_only).summary)
        elif args.command == "voice-db":
            from sommus import voicedb

            db = voicedb.VoiceDB(config.ROOT / "data")
            if args.tool_name == "build":
                path = voicedb.build_candidate(db)
                print(
                    f"Wrote {path.relative_to(config.ROOT)}. Nothing reads it: voice ID stays off until it is renamed "
                    "voiceprint.json."
                    if path
                    else "Not enough data to build a candidate yet."
                )
            else:
                print(voicedb.report(db))
        elif args.command == "sleep-hash":
            from sommus import sleepmode

            if not args.tool_name:
                console.print("usage: sommus sleep-hash <phrase>, or `sommus sleep-hash -` to read it from stdin")
            else:
                phrase = sys.stdin.read() if args.tool_name == "-" else args.tool_name
                print(sleepmode.digest(phrase))
        elif args.command == "stats":
            from sommus import stats

            out = stats.write(
                config.ROOT / "data" / "sommus.db",
                config.ROOT / "data" / "evals",
                config.ROOT / "docs" / "MEASUREMENTS.md",
            )
            console.print(f"Wrote {out.relative_to(config.ROOT)}")
        elif args.command == "voices":
            names = [n for n in [args.tool_name, *args.tool_args] if n]
            asyncio.run(live_voices(names) if args.gemini else voices(names))
        elif args.command in ("start", "stop", "status"):
            asyncio.run(service(args.command))
        elif args.command == "serve":
            from sommus import server

            asyncio.run(server.serve(lambda line: print(f"{datetime.now():%H:%M:%S} {line}", flush=True)))
        elif args.command == "ui":
            from sommus.interfaces import ui

            ui.run()
        elif args.command == "live" and config.this_mac():
            raise SystemExit(
                f"This is the {config.this_mac()} Mac (SOMMUS_MAC in .env): it only serves its tools with "
                "`sommus node`. Live mode runs on the main Mac only, so two Macs never answer at once."
            )
        elif args.command == "node":
            from sommus import remote

            remote.serve(config.load(), lambda line: console.print(f"[bold magenta]Sommus[/] [dim]{line}[/]"))
        else:
            asyncio.run(commands[args.command]())
    except KeyboardInterrupt:
        pass
