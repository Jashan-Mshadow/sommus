"""The local detector: Ultralytics YOLO on the Mac (MPS when available), frames in memory only.

Ultralytics keeps a settings file and, by default, sends anonymous usage analytics and installs missing packages
at run time. `prepare()` points its config folder into this repo's `data/ultralytics`, turns analytics (`sync`)
off and auto-install off, before Ultralytics is imported. Weights live in `data/models/`.

Models: `yolo11n.pt` (COCO's 80 classes: person, cell phone, cup, bottle, book, remote, laptop...) is the fast
default. `yoloe-11s-seg-pf.pt` (YOLOE, prompt-free, a much larger open vocabulary) needs no text encoder.
YOLO-World and prompted YOLOE need a CLIP text model, which Ultralytics installs from git at run time: not done
here.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CONFIG_DIR = ROOT / "data" / "ultralytics"
MODELS = ROOT / "data" / "models"
DEFAULT_MODEL = "yolo11n.pt"


@dataclass(frozen=True)
class Detection:
    label: str
    confidence: float
    box: tuple[float, float, float, float]  # x1, y1, x2, y2, as fractions of the frame (0..1)


def prepare() -> None:
    """Before `import ultralytics`: settings in data/, no analytics, no installing packages at run time."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    MODELS.mkdir(parents=True, exist_ok=True)
    os.environ["YOLO_CONFIG_DIR"] = str(CONFIG_DIR)
    os.environ["YOLO_AUTOINSTALL"] = "false"
    os.environ["YOLO_VERBOSE"] = "false"
    # Offline once the weights are here: no analytics, no update checks. (A missing model still needs one download.)
    if any(MODELS.glob("*.pt")):
        os.environ["YOLO_OFFLINE"] = "true"
    folder = CONFIG_DIR / "Ultralytics"  # Ultralytics adds this sub-folder to YOLO_CONFIG_DIR
    folder.mkdir(parents=True, exist_ok=True)
    settings = folder / "settings.json"
    current = json.loads(settings.read_text()) if settings.exists() else {}
    current.update(sync=False, weights_dir=str(MODELS), runs_dir=str(ROOT / "data" / "ultralytics-runs"))
    settings.write_text(json.dumps(current, indent=1))


class Detector:
    def __init__(self, model: str = DEFAULT_MODEL, confidence: float = 0.35, device: str | None = None):
        prepare()
        from ultralytics import YOLO

        path = MODELS / model
        self.name = model
        self.model = YOLO(str(path) if path.exists() else model)  # a bare name downloads into the cwd
        if not path.exists() and Path(model).exists():
            Path(model).replace(path)
        self.confidence = confidence
        self.device = device or self._device()

    @staticmethod
    def _device() -> str:
        import torch

        return "mps" if torch.backends.mps.is_available() else "cpu"

    def __call__(self, frame) -> list[Detection]:
        """One BGR frame (numpy, as OpenCV reads it) → detections. Nothing is kept."""
        result = self.model.predict(frame, conf=self.confidence, device=self.device, verbose=False)[0]
        height, width = result.orig_shape
        names = result.names
        out = []
        for box, cls, conf in zip(result.boxes.xyxy.tolist(), result.boxes.cls.tolist(), result.boxes.conf.tolist(),
                                  strict=True):  # fmt: skip
            x1, y1, x2, y2 = box
            out.append(
                Detection(names[int(cls)], round(float(conf), 3), (x1 / width, y1 / height, x2 / width, y2 / height))
            )
        return out
