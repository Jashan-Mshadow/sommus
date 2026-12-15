"""Talk vs Live on the same recorded prompts: how long after he stops talking does the first reply audio come?

    uv run python scripts/voice_ab.py [--runs 2] [--only talk|live] [--interrupt]

Silent by design: the prompts are written to WAV files with macOS `say -o` (nothing plays), talk runs with
`--file ... --out ... --fake-tools` (no speaker, no server, tools only pretend), and live's audio comes back
into memory and is thrown away. Free: talk's brain and Gemini Live both use the free AI Studio key.

Results go to data/ab/results.json and a table on stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "ab"
PROMPTS = [
    "What's the capital of Australia?",
    "How far away is the moon, roughly?",
    "Give me one tip for staying focused while studying.",
    "What's seventeen times twelve?",
    "Turn the volume down to thirty.",
    "Why is the sky blue? Keep it short.",
    "Set the brightness to fifty.",
    "Pause the music.",
]
INTERRUPT_LONG = "Tell me the whole history of the Roman Empire, in detail."
INTERRUPT_CUT = "Stop. Actually, just tell me what two plus two is."
RATE = 16_000


def make_wav(text: str, path: Path, voice: str = "Daniel") -> np.ndarray:
    """Write `text` as 16 kHz mono WAV with macOS `say -o`: a file only, nothing is played."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = path.with_name(path.stem + ".say.wav")
    subprocess.run(["say", "-v", voice, "-o", str(raw), "--file-format=WAVE", "--data-format=LEI16@16000", text],
                   check=True)  # fmt: skip
    audio, rate = sf.read(raw, dtype="float32")
    raw.unlink(missing_ok=True)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    assert rate == RATE, rate
    sf.write(path, audio, RATE)
    return audio


# ------------------------------------------------------------------------------------------------------ talk

FIRST = re.compile(r"\[first audio ([\d.]+) s")
MODEL_FIRST = re.compile(r"'model_first':\s*([\d.]+)")
HEARD = re.compile(r"you › (.+)")
TOOLS = re.compile(r"→ (\w+)\(")


def run_talk(wav: Path, fast: bool = False) -> dict:
    out = wav.with_name(wav.stem + ".talk-reply.wav")
    started = time.monotonic()
    done = subprocess.run(
        ["uv", "run", "--quiet", "sommus", "talk", "--file", str(wav), "--out", str(out), "--fake-tools"]
        + (["--fast-path"] if fast else []),
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    text = done.stdout + done.stderr
    joined = " ".join(text.split())
    timings = {}
    if m := FIRST.search(text):
        timings["first_audio"] = float(m.group(1))
    if m := MODEL_FIRST.search(joined):
        timings["model_first"] = float(m.group(1))
    heard = HEARD.search(text)
    reply = f"(heard: {heard.group(1).strip()}; tools: {', '.join(TOOLS.findall(text)) or 'none'})" if heard else ""
    seconds = len(sf.read(out)[0]) / 24_000 if out.exists() else 0.0
    return {
        "engine": "talk-fast" if fast else "talk",
        "first_audio": timings.get("first_audio"),
        "timings": timings,
        "reply_seconds": round(seconds, 2),
        "reply": reply[:200],
        "wall": round(time.monotonic() - started, 1),
        "ok": done.returncode == 0 and "first_audio" in timings,
        "error": "" if done.returncode == 0 else text[-400:],
    }


# ------------------------------------------------------------------------------------------------------ live


async def run_live(audio: np.ndarray, interrupt: np.ndarray | None = None) -> dict:
    sys.path.insert(0, str(ROOT / "src"))
    from google import genai
    from google.genai import types

    from sommus import config
    from sommus.interfaces import live

    config.load()
    settings = config.section("live")
    client = genai.Client(api_key=live.gemini_key())
    system = live.instructions("Sommus", "Jashan", persona=settings.get("persona", "butler"))
    cfg = live.live_config(system, [], settings.get("voice", ""), "low", None)
    result = {"engine": "live", "first_audio": None, "reply": "", "ok": False, "error": ""}
    try:
        async with client.aio.live.connect(model=settings.get("model", "gemini-3.8-live"), config=cfg) as session:
            said: list[str] = []
            first: dict[str, float] = {}
            stopped_at: dict[str, float] = {}
            got_audio = asyncio.Event()

            async def receive():
                async for message in session.receive():
                    content = message.server_content
                    if content is None:
                        continue
                    if content.interrupted:
                        first.setdefault("interrupted", time.monotonic())
                    if content.model_turn:
                        for part in content.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                now = time.monotonic()
                                key = "after_cut" if "cut_end" in stopped_at else "audio"
                                first.setdefault(key, now)
                                got_audio.set()
                    if content.output_transcription and content.output_transcription.text:
                        said.append(content.output_transcription.text)
                    if content.turn_complete and ("cut_end" in stopped_at or interrupt is None):
                        if "audio" in first and (interrupt is None or "after_cut" in first):
                            return

            async def send(samples: np.ndarray, key: str):
                step = int(RATE * 0.1)
                start = time.monotonic()
                for i in range(0, len(samples), step):
                    chunk = samples[i : i + step]
                    await session.send_realtime_input(
                        audio=types.Blob(data=live.to_pcm16([chunk]), mime_type=f"audio/pcm;rate={RATE}")
                    )
                    due = start + (i + step) / RATE
                    if (wait := due - time.monotonic()) > 0:
                        await asyncio.sleep(wait)
                stopped_at[key] = time.monotonic()

            async def silence(seconds: float):
                quiet = np.zeros(int(RATE * 0.1), dtype=np.float32)
                for _ in range(int(seconds * 10)):
                    await session.send_realtime_input(
                        audio=types.Blob(data=live.to_pcm16([quiet]), mime_type=f"audio/pcm;rate={RATE}")
                    )
                    await asyncio.sleep(0.1)

            receiver = asyncio.create_task(receive())
            await silence(0.5)
            await send(audio, "end")
            silent = asyncio.create_task(silence(12))
            await asyncio.wait_for(got_audio.wait(), 15)
            if interrupt is not None:
                await asyncio.sleep(1.5)  # it's talking now: cut in
                silent.cancel()
                await send(interrupt, "cut_end")
                silent = asyncio.create_task(silence(12))
            await asyncio.wait_for(receiver, 25)
            silent.cancel()
            result.update(
                first_audio=round(first["audio"] - stopped_at["end"], 2),
                reply=" ".join("".join(said).split())[:200],
                ok=True,
            )
            if interrupt is not None:
                result["stopped_after_cut_start"] = (
                    round(first["interrupted"] - (stopped_at["cut_end"] - len(interrupt) / RATE), 2)
                    if "interrupted" in first
                    else None
                )
                result["answer_after_cut"] = (
                    round(first["after_cut"] - stopped_at["cut_end"], 2) if "after_cut" in first else None
                )
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"[:300]
    return result


# ------------------------------------------------------------------------------------------------------ main


def table(rows: list[dict]) -> str:
    out = ["| engine | prompt | first audio (s) | reply |", "|---|---|---|---|"]
    for r in rows:
        first = f"{r['first_audio']:.2f}" if r.get("first_audio") is not None else "failed"
        out.append(f"| {r['engine']} | {r['prompt'][:40]} | {first} | {r.get('reply', '')[:60]} |")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--only", choices=["talk", "live"])
    parser.add_argument("--interrupt", action="store_true", help="also measure live's interruption handling")
    parser.add_argument("--fast", action="store_true", help="talk with its fast path on (early tool start)")
    parser.add_argument("--prompts", help="comma-separated prompt numbers to run, e.g. 4")
    args = parser.parse_args()
    rows: list[dict] = []
    chosen = {int(n) for n in args.prompts.split(",")} if args.prompts else set(range(len(PROMPTS)))
    for i, prompt in enumerate(PROMPTS):
        if i not in chosen:
            continue
        wav = OUT / f"prompt-{i}.wav"
        audio = make_wav(prompt, wav)
        for run in range(args.runs):
            if args.only != "live":
                row = run_talk(wav, fast=args.fast) | {"prompt": prompt, "run": run}
                rows.append(row)
                print(json.dumps(row), flush=True)
            if args.only != "talk":
                row = asyncio.run(run_live(audio)) | {"prompt": prompt, "run": run}
                rows.append(row)
                print(json.dumps(row), flush=True)
    if args.interrupt and args.only != "talk":
        long, cut = make_wav(INTERRUPT_LONG, OUT / "long.wav"), make_wav(INTERRUPT_CUT, OUT / "cut.wav")
        for run in range(args.runs):
            row = asyncio.run(run_live(long, cut)) | {"prompt": "interrupt: " + INTERRUPT_LONG, "run": run}
            rows.append(row)
            print(json.dumps(row), flush=True)
    (OUT / "results.json").write_text(json.dumps(rows, indent=1))
    print(table(rows))
    for engine in ("talk", "talk-fast", "live"):
        values = [r["first_audio"] for r in rows if r["engine"] == engine and r.get("first_audio") is not None]
        failed = sum(1 for r in rows if r["engine"] == engine and not r["ok"])
        if values:
            print(
                f"{engine}: median first audio {statistics.median(values):.2f} s over {len(values)} "
                f"(min {min(values):.2f}, max {max(values):.2f}); failed {failed}"
            )


if __name__ == "__main__":
    main()
