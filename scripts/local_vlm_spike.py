"""Spike: describe a camera frame on the Mac with mlx-vlm, no cloud, and time it against Gemini Live's ~0.9 s.

    HF_HOME=data/hf uv run --extra vision python scripts/local_vlm_spike.py mlx-community/SmolVLM-256M-Instruct-bf16

The frame is Ultralytics' bundled sample photo (never the webcam). Weights go to HF_HOME (keep it inside data/).
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("YOLO_CONFIG_DIR", str(ROOT / "data" / "ultralytics"))
QUESTIONS = ["Describe what you see in one sentence.", "What colour is the tie?", "How many people are there?"]


def main(model_id: str) -> None:
    import cv2
    import ultralytics
    from mlx_vlm import generate, load
    from mlx_vlm.prompt_utils import apply_chat_template
    from mlx_vlm.utils import load_config

    image = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "zidane.jpg"))
    image = cv2.resize(image, (640, round(image.shape[0] * 640 / image.shape[1])))
    path = Path(tempfile.mkdtemp()) / "frame.jpg"
    cv2.imwrite(str(path), image)
    started = time.monotonic()
    model, processor = load(model_id)
    config = load_config(model_id)
    print(f"{model_id}: loaded in {time.monotonic() - started:.1f} s")
    for question in QUESTIONS:
        prompt = apply_chat_template(processor, config, question, num_images=1)
        t = time.monotonic()
        out = generate(model, processor, prompt, [str(path)], max_tokens=40, verbose=False)
        text = getattr(out, "text", out)
        print(f"  {time.monotonic() - t:.2f} s  {question} -> {' '.join(str(text).split())[:120]}")
    path.unlink(missing_ok=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "mlx-community/SmolVLM-256M-Instruct-bf16")
