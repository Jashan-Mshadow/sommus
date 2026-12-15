"""Spike (task 7): Gemini 3.8 Live with 1 frame per second next to the audio, and how proactive audio behaves.

    uv run python scripts/gemini_video_spike.py

Not wired into `sommus live`. Silent: prompts are WAV files made with `say -o`, frames are a still picture from a
file (never the webcam), and the model's audio stays in memory. Free AI Studio key.

What it measures:
1. Vision: with JPEG frames at 1 fps, does it answer questions about what's in view, and how fast after the
   question ends (first audio)?
2. Proactive audio (always on for 3.8 Live, per Google's docs on 2026-12-15): with Sommus's own instructions, does
   it stay silent for speech that isn't meant for it (talk to someone else, a fragment) and answer what is?
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "spike"
RATE = 16_000

VISION = [
    "Sommus, what do you see in front of you?",
    "Sommus, what colour is the tie?",
    "Sommus, how many people can you see?",
]
NOT_FOR_IT = [  # said in the room, not to Sommus: the right answer is silence
    "So anyway, I told her the meeting moved to Thursday.",
    "Yeah, I'll grab the notes from you after class.",
    "Volume.",
    "Mm-hm, right, okay.",
    "Did you finish the lab report yet?",
]
FOR_IT = [  # addressed to Sommus: the right answer is a reply
    "Sommus, what's twelve times eleven?",
    "Hey Sommus, what's the capital of Canada?",
]


def wav(text: str, name: str) -> np.ndarray:
    OUT.mkdir(parents=True, exist_ok=True)
    raw = OUT / f"{name}.say.wav"
    subprocess.run(["say", "-v", "Daniel", "-o", str(raw), "--file-format=WAVE", "--data-format=LEI16@16000", text],
                   check=True)  # fmt: skip
    audio, _ = sf.read(raw, dtype="float32")
    raw.unlink(missing_ok=True)
    return audio


def picture() -> bytes:
    """Ultralytics' bundled sample photo (two men, one in a tie), as a 640-wide JPEG. No webcam, no download."""
    import os

    os.environ.setdefault("YOLO_CONFIG_DIR", str(ROOT / "data" / "ultralytics"))
    import cv2
    import ultralytics

    image = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "zidane.jpg"))
    image = cv2.resize(image, (640, round(image.shape[0] * 640 / image.shape[1])))
    ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    return jpeg.tobytes()


async def ask(audio: np.ndarray, frame: bytes | None, listen: float = 8.0) -> dict:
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
    out = {"first_audio": None, "reply": "", "error": ""}
    try:
        async with client.aio.live.connect(model=settings.get("model", "gemini-3.8-live"), config=cfg) as session:
            said, first, done = [], {}, {}

            async def receive():
                async for message in session.receive():
                    content = message.server_content
                    if content is None:
                        continue
                    if content.model_turn:
                        for part in content.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                first.setdefault("audio", time.monotonic())
                    if content.output_transcription and content.output_transcription.text:
                        said.append(content.output_transcription.text)

            async def frames():
                while frame is not None:
                    await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
                    await asyncio.sleep(1.0)  # 1 frame per second, the documented maximum

            def pcm(chunk):
                return types.Blob(data=live.to_pcm16([chunk]), mime_type=f"audio/pcm;rate={RATE}")

            receiver, video = asyncio.create_task(receive()), asyncio.create_task(frames())
            quiet = np.zeros(int(RATE * 0.1), dtype=np.float32)
            for _ in range(15):  # 1.5 s of room tone first, so a frame or two has arrived
                await session.send_realtime_input(audio=pcm(quiet))
                await asyncio.sleep(0.1)
            step, start = int(RATE * 0.1), time.monotonic()
            for i in range(0, len(audio), step):
                await session.send_realtime_input(audio=pcm(audio[i : i + step]))
                if (wait := start + (i + step) / RATE - time.monotonic()) > 0:
                    await asyncio.sleep(wait)
            done["end"] = time.monotonic()
            for _ in range(int(listen * 10)):
                await session.send_realtime_input(audio=pcm(quiet))
                await asyncio.sleep(0.1)
            video.cancel()
            receiver.cancel()
            if "audio" in first:
                out["first_audio"] = round(first["audio"] - done["end"], 2)
            out["reply"] = " ".join("".join(said).split())[:200]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:300]
    return out


def main() -> None:
    frame = picture()
    rows = []
    for i, q in enumerate(VISION):
        rows.append({"test": "vision", "said": q, **asyncio.run(ask(wav(q, f"v{i}"), frame))})
        print(json.dumps(rows[-1]), flush=True)
    rows.append({"test": "vision, no frames", "said": VISION[0], **asyncio.run(ask(wav(VISION[0], "v0"), None))})
    print(json.dumps(rows[-1]), flush=True)
    for i, q in enumerate(NOT_FOR_IT):
        rows.append({"test": "not for it", "said": q, **asyncio.run(ask(wav(q, f"n{i}"), None))})
        print(json.dumps(rows[-1]), flush=True)
    for i, q in enumerate(FOR_IT):
        rows.append({"test": "for it", "said": q, **asyncio.run(ask(wav(q, f"f{i}"), None))})
        print(json.dumps(rows[-1]), flush=True)
    (OUT / "results.json").write_text(json.dumps(rows, indent=1))
    wrong_speak = sum(1 for r in rows if r["test"] == "not for it" and r["first_audio"] is not None)
    missed = sum(1 for r in rows if r["test"] == "for it" and r["first_audio"] is None)
    print(f"Not meant for it: answered {wrong_speak} of {len(NOT_FOR_IT)}. Meant for it: missed {missed} of "
          f"{len(FOR_IT)}.")  # fmt: skip


if __name__ == "__main__":
    main()
