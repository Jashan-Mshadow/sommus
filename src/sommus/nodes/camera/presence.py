"""Learning Jashan's face from the Mac's own webcam, and knowing whether he's at the desk (docs/decisions/0026).

The webcam stands in for the room camera until the Tapo is up. `sommus face learn` teaches it his face, `test` says who
it sees, `watch` (or `[face] enabled` in `sommus live`) keeps `data/presence.json` current.

What is kept, all in the gitignored data folder on this Mac: numbers for each look (people.py), and small 112x112
pictures of *his* face so a better model can learn from them later. A frame is never saved, and neither is anyone
else's face: other people in view are only counted. Nobody is greeted, asked or reported from a laptop's webcam.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from sommus.nodes.camera.faces import GOOD, LEARN, Face
from sommus.people import People

LEFT_AFTER = 120.0  # seconds unseen before he has left: looking down at paper isn't leaving
LOOKS = 2  # sightings in a row before he is said to be there
STALE = 30.0  # presence.json older than this: the camera is off, so say nothing about the room
SURE = 0.10  # this far over the threshold before a picture is kept as his
KEEP_EVERY = 600.0  # at most one picture per ten minutes while watching
MAX_PICTURES = 500


@dataclass(frozen=True)
class Pose:
    say: str
    turned: float = 0.0  # 1 his left, -1 his right, 0 anywhere near the front
    looks: int = 3


POSES = (
    Pose("Look straight at the screen", looks=4),
    Pose("Turn your head a little to your left", 1),
    Pose("Now a little to your right", -1),
    Pose("Chin up a bit"),
    Pose("Chin down, like reading your desk"),
    Pose("Sit back the way you normally do"),
)
POSE_SECONDS = 15.0  # per pose; then on to the next one
SETTLE = 1.5  # seconds to move into a pose before it counts
APART = 0.35  # seconds between two looks, so they aren't the same picture twice
TURN = 0.12  # how far the nose has to move for a turned head
SAME_PERSON = 0.30  # a look this unlike all the others is someone else, or a bad one


def fits(pose: Pose, face: Face) -> bool:
    return face.turn * pose.turned >= TURN if pose.turned else abs(face.turn) < 0.5


def why_not(faces: list[Face], pose: Pose) -> str:
    """What to tell him when a frame can't be used, or ''."""
    if not faces:
        return "I can't see a face"
    if len(faces) > 1 and _area(faces[1]) > _area(faces[0]) / 4:
        return "I can see someone else too: just you for this"
    if faces[0].quality < LEARN:
        return "too far, too dark or blurry: move closer, face a light"
    if not fits(pose, faces[0]):
        return "a bit further" if pose.turned else "face me a bit more"
    return ""


def _area(face: Face) -> float:
    x1, y1, x2, y2 = face.box
    return (x2 - x1) * (y2 - y1)


def learn(
    frames: Iterable[tuple[float, np.ndarray]],
    finder: Callable[[np.ndarray], list[Face]],
    tell: Callable[[str], None],
    poses: tuple[Pose, ...] = POSES,
) -> list[Face]:
    """Good looks at one person, a few per pose. `tell` gets each instruction and why a pose isn't working."""
    looks: list[Face] = []
    waiting = iter(poses)
    pose = next(waiting)
    began = last = None
    taken, said = 0, ""
    for t, frame in frames:
        if began is None:
            began = t
            tell(pose.say)
        if t - began < SETTLE or (last is not None and t - last < APART):
            continue
        faces = finder(frame)
        why = why_not(faces, pose)
        if not why and looks and max(float(k.vector @ faces[0].vector) for k in looks) < SAME_PERSON:
            why = "that doesn't look like the same person"
        if why and why != said:
            tell(f"  {why}")
            said = why
        if not why:
            looks.append(faces[0])
            taken, last = taken + 1, t
        if taken >= pose.looks or t - began > POSE_SECONDS:
            tell(f"  got {taken}")
            pose = next(waiting, None)
            if pose is None:
                break
            taken, said, began = 0, "", None
    return looks


class Pictures:
    """Small pictures of his face, for a better model later: `data/faces/*.png`."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.last = -KEEP_EVERY

    def count(self) -> int:
        return len(list(self.folder.glob("*.png")))

    def keep(self, face: Face, kind: str) -> None:
        import cv2

        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o700)
        cv2.imwrite(str(self.folder / f"{kind}-{datetime.now():%Y%m%d-%H%M%S-%f}.png"), face.crop)

    def maybe(self, face: Face, t: float) -> None:
        if t - self.last >= KEEP_EVERY and self.count() < MAX_PICTURES:
            self.keep(face, "seen")
            self.last = t

    def forget(self) -> int:
        gone = list(self.folder.glob("*.png"))
        for path in gone:
            path.unlink()
        return len(gone)


class Presence:
    """Who is in view, from the faces in each frame. `names` maps a name to the time they arrived."""

    def __init__(self, people: People, pictures: Pictures | None = None, owner: str = ""):
        self.people, self.pictures, self.owner = people, pictures, owner
        self.since: dict[str, float] = {}
        self.seen: dict[str, float] = {}
        self._looks: dict[str, int] = {}
        self.others = 0

    def feed(self, t: float, faces: list[Face]) -> list[tuple[str, str]]:
        """("arrived" | "left", name) for whatever changed."""
        changes, now, self.others = [], set(), 0
        for face in faces:
            if face.quality < GOOD:
                continue
            found = self.people.recognize(face=face.vector)
            if not found.known:
                self.others += 1
                continue
            name = found.person.name
            now.add(name)
            if name in self.since:
                self.seen[name] = t
            if (
                self.pictures and name == self.owner and face.quality >= LEARN
                and found.score >= found.threshold + SURE
            ):  # fmt: skip
                self.pictures.maybe(face, t)
        self._looks = {name: self._looks.get(name, 0) + 1 for name in now}
        for name in now - set(self.since):
            if self._looks[name] >= LOOKS:
                self.since[name] = self.seen[name] = t
                changes.append(("arrived", name))
        for name in [n for n, at in self.seen.items() if t - at > LEFT_AFTER]:
            del self.seen[name], self.since[name]
            changes.append(("left", name))
        return changes


def write(path: Path, presence: Presence, t: float, now: float | None = None) -> None:
    now = time.time() if now is None else now
    body = {"at": now, "others": presence.others, "people": {n: now - (t - at) for n, at in presence.since.items()}}
    part = path.with_suffix(".part")
    part.write_text(json.dumps(body))
    part.replace(path)


def read(path: Path, now: float | None = None) -> str:
    """The answer to "who's here", from the file the watcher keeps."""
    now = time.time() if now is None else now
    try:
        body = json.loads(path.read_text())
    except (OSError, ValueError):
        return CAMERA_OFF
    if now - body.get("at", 0) > STALE:
        return CAMERA_OFF
    people = [f"{name} (since {datetime.fromtimestamp(at):%-I:%M %p})" for name, at in body.get("people", {}).items()]
    others = body.get("others", 0)
    if others:
        people.append(f"{others} other {'person' if others == 1 else 'people'} I don't know")
    return "At the Mac: " + ", ".join(people) + "." if people else NOBODY


CAMERA_OFF = "The Mac's camera isn't watching, so I can't tell who is there."
NOBODY = "Nobody is in front of the Mac's camera."


def watch(
    source: int | str,
    finder: Callable[[np.ndarray], list[Face]],
    presence: Presence,
    path: Path,
    fps: float = 1.0,
    changed: Callable[[str, str], None] = lambda _what, _name: None,
    stop: Callable[[], bool] = lambda: False,
) -> None:
    """Keep `path` current until `stop()`. Blocking: run it in a thread. The file goes when watching ends."""
    from sommus.nodes.camera.frames import frames

    try:
        for t, frame in frames(source, fps, realtime=not isinstance(source, str)):
            for what, name in presence.feed(t, finder(frame)):
                changed(what, name)
            write(path, presence, t)
            if stop():
                return
    finally:
        path.unlink(missing_ok=True)
