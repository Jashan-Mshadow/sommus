"""Who is that? Faces to numbers, on this Mac only.

Two small models from OpenCV's zoo (MIT and Apache-2.0, unlike InsightFace's non-commercial ones), 39 MB together,
on the CPU: YuNet finds faces and their eyes, nose and mouth; SFace turns an aligned 112x112 face into 128 numbers.
Two looks at the same person point the same way. people.py keeps the numbers and decides who it is.

Each look also gets a quality from 0 to 1 (big enough, facing the camera, sharp): a blur or a side view shouldn't
teach Sommus anything, or be called a stranger. Measured in docs/decisions/0026.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HUB = "https://huggingface.co/opencv/"
# Pinned to a commit and a checksum: a changed file is refused, not used.
MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        "face_detection_yunet/resolve/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "face_recognition_sface_2021dec.onnx": (
        "face_recognition_sface/resolve/3d7082438a6e4551e840c9b2bb60b71e8da4b524/",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
}
DETECTOR, RECOGNISER = MODELS
FULL_WIDTH = 80  # pixels: a face this wide has all the detail SFace can use (it shrinks to 112)
FULL_SHARPNESS = 60.0  # variance of the Laplacian on the aligned face; motion blur is well under this
GOOD = 0.5  # a look worth deciding on
LEARN = 0.6  # a look worth learning from


@dataclass(frozen=True)
class Face:
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 as fractions of the frame
    quality: float
    turn: float  # -1..1: which way the nose points (0 = at the camera)
    vector: np.ndarray = field(repr=False)
    crop: np.ndarray = field(repr=False)  # the aligned 112x112 face, for the caller to use or drop


def fetch(name: str, folder: Path) -> Path:
    path = folder / name
    if not path.exists():
        import httpx2  # not urllib: this Python has no CA certificates

        where, checksum = MODELS[name]
        response = httpx2.get(HUB + where + name, timeout=120, follow_redirects=True)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != checksum:
            raise RuntimeError(f"{name} isn't the file it should be (checksum differs); not using it.")
        folder.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(response.content)
        part.rename(path)
    return path


def turn_of(eyes_and_nose: np.ndarray) -> float:
    """How far the nose sits from the middle of the eyes, in eye distances: 0 facing the camera, about +-1 side on."""
    right, left, nose = eyes_and_nose[:3]
    between = left - right
    distance = float(np.linalg.norm(between)) or 1.0
    along = float((nose - (right + left) / 2) @ between) / distance**2
    return float(np.clip(2 * along, -1, 1))


def quality_of(score: float, width: float, turn: float, sharpness: float) -> float:
    size, sharp = min(1.0, width / FULL_WIDTH), min(1.0, sharpness / FULL_SHARPNESS)
    return round(float(score * size * sharp * (1 - 0.6 * abs(turn))), 3)


class FaceFinder:
    def __init__(self, folder: Path, min_score: float = 0.8):
        os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")  # it warns about its own new graph engine at every start
        import cv2

        self.cv2 = cv2
        self.detector = cv2.FaceDetectorYN.create(str(fetch(DETECTOR, folder)), "", (320, 320), min_score)
        self.recogniser = cv2.FaceRecognizerSF.create(str(fetch(RECOGNISER, folder)), "")

    def __call__(self, frame: np.ndarray) -> list[Face]:
        """Every face in a BGR frame, biggest first. Nothing is kept here."""
        height, width = frame.shape[:2]
        self.detector.setInputSize((width, height))
        _, rows = self.detector.detect(frame)
        faces = []
        for row in rows if rows is not None else []:
            x, y, w, h = (float(v) for v in row[:4])
            crop = self.recogniser.alignCrop(frame, row)
            grey = self.cv2.cvtColor(crop, self.cv2.COLOR_BGR2GRAY)
            sharpness = float(self.cv2.Laplacian(grey, self.cv2.CV_64F).var())
            turn = turn_of(row[4:14].reshape(5, 2))
            vector = self.recogniser.feature(crop).ravel().copy()
            faces.append(
                Face(
                    (x / width, y / height, (x + w) / width, (y + h) / height),
                    quality_of(float(row[14]), w, turn, sharpness),
                    turn,
                    vector / (np.linalg.norm(vector) or 1),
                    crop,
                )  # fmt: skip
            )
        return sorted(faces, key=lambda f: (f.box[0] - f.box[2]) * (f.box[3] - f.box[1]))
