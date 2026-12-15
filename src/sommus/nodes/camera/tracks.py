"""A small IoU tracker: the same label in an overlapping box from one frame to the next is the same thing."""

from __future__ import annotations

from dataclasses import dataclass, field

from sommus.nodes.camera.detector import Detection

Box = tuple[float, float, float, float]


def iou(a: Box, b: Box) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def centre(box: Box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _jump(a: Box, b: Box) -> float:
    (ax, ay), (bx, by) = centre(a), centre(b)
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


@dataclass
class Track:
    id: int
    label: str
    history: list[tuple[float, Box]] = field(default_factory=list)  # (time, box), newest last
    missed: int = 0

    @property
    def box(self) -> Box:
        return self.history[-1][1]

    @property
    def last_seen(self) -> float:
        return self.history[-1][0]


class Tracker:
    def __init__(self, min_iou: float = 0.2, max_missed: int = 4, keep: int = 40, max_jump: float = 0.3):
        self.min_iou, self.max_missed, self.keep = min_iou, max_missed, keep
        # A falling phone moves more than its own size between frames, so boxes stop overlapping: then the nearest
        # track of the same label within `max_jump` (fraction of the frame) is still the same thing.
        self.max_jump = max_jump
        self.tracks: dict[int, Track] = {}
        self._next = 1

    def update(self, t: float, detections: list[Detection]) -> list[Track]:
        """Match each detection to the best overlapping live track of its label, else start a new track."""
        unmatched = dict(self.tracks)
        for d in sorted(detections, key=lambda d: -d.confidence):
            best = max(
                (tr for tr in unmatched.values() if tr.label == d.label),
                key=lambda tr: iou(tr.box, d.box),
                default=None,
            )
            if best is None or iou(best.box, d.box) < self.min_iou:
                best = min(
                    (tr for tr in unmatched.values() if tr.label == d.label and _jump(tr.box, d.box) <= self.max_jump),
                    key=lambda tr: _jump(tr.box, d.box),
                    default=None,
                )
            if best is not None:
                best.history.append((t, d.box))
                del best.history[: -self.keep]
                best.missed = 0
                del unmatched[best.id]
            else:
                track = Track(self._next, d.label, [(t, d.box)])
                self.tracks[track.id] = track
                self._next += 1
        for track in unmatched.values():
            track.missed += 1
            if track.missed > self.max_missed:
                del self.tracks[track.id]
        return list(self.tracks.values())
