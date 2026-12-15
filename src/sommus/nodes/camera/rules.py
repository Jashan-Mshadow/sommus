"""Tracks to events: who came in or left, something dropped, a device left on in an empty room.

"Dropped" (the plan's rule): an object that was near a person's hands, moved down fast, and then stayed low and
still. Hands are approximated as the middle band of a person's box (no pose model yet). All positions are
fractions of the frame, times in seconds.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sommus import events
from sommus.nodes.camera.tracks import Box, Track, centre

PEOPLE = {"person"}
IGNORED = {"person", "chair", "couch", "bed", "dining table", "tv", "refrigerator", "oven", "sink", "toilet"}


@dataclass
class Settings:
    enter_seconds: float = 2.0  # a person in view this long has come in
    leave_seconds: float = 8.0  # nobody in view this long: they left
    fall_speed: float = 0.6  # frame heights per second, downward
    still_seconds: float = 1.5  # after the fall, stays put this long
    still_move: float = 0.03  # "still": the centre moves less than this
    low_line: float = 0.55  # the lower part of the frame (the floor in a desk-height view)
    near_hands: float = 0.12  # distance from a person's hand band, as a fraction of the frame


def near_hands(obj: Box, person: Box, margin: float) -> bool:
    """Inside (or within `margin` of) the band from 35% to 75% of the person's height: where hands usually are."""
    top = person[1] + 0.35 * (person[3] - person[1])
    bottom = person[1] + 0.75 * (person[3] - person[1])
    cx, cy = centre(obj)
    return person[0] - margin <= cx <= person[2] + margin and top - margin <= cy <= bottom + margin


class Rules:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()
        self.present = False
        self._seen_since: float | None = None
        self._last_person: float | None = None
        self._held: dict[int, float] = {}  # object track id -> last time it was near hands
        self._fell: dict[int, float] = {}  # object track id -> when the fall ended
        self._reported: set[int] = set()

    def step(self, t: float, tracks: Iterable[Track]) -> list[events.Event]:
        tracks = list(tracks)
        out: list[events.Event] = []
        people = [tr for tr in tracks if tr.label in PEOPLE and tr.last_seen == t]
        out += self._presence(t, bool(people))
        for obj in tracks:
            if obj.label in IGNORED or obj.id in self._reported:
                continue
            if any(near_hands(obj.box, p.box, self.s.near_hands) for p in people):
                self._held[obj.id] = t
            if event := self._dropped(t, obj):
                out.append(event)
        return out

    def _presence(self, t: float, someone: bool) -> list[events.Event]:
        if someone:
            self._last_person = t
            if self._seen_since is None:
                self._seen_since = t
            if not self.present and t - self._seen_since >= self.s.enter_seconds:
                self.present = True
                return [events.PersonEntered(source="camera")]
            return []
        self._seen_since = None
        if self.present and self._last_person is not None and t - self._last_person >= self.s.leave_seconds:
            self.present = False
            return [events.PersonLeft(source="camera")]
        return []

    def _dropped(self, t: float, obj: Track) -> events.ObjectDropped | None:
        held_at = self._held.get(obj.id)
        if held_at is None or len(obj.history) < 3:
            return None
        if obj.id not in self._fell:
            # a fast downward move, starting at most a second after it was near hands
            for (t0, b0), (t1, b1) in zip(obj.history, obj.history[1:], strict=False):
                if t1 <= t0 or t0 < held_at - 1.0:
                    continue
                speed = (centre(b1)[1] - centre(b0)[1]) / (t1 - t0)
                if speed >= self.s.fall_speed and centre(b1)[1] >= self.s.low_line:
                    self._fell[obj.id] = t1
                    break
            return None
        since = self._fell[obj.id]
        if t - since < self.s.still_seconds:
            return None
        lowest = max(centre(b)[1] for ts, b in obj.history if ts >= since)
        if lowest - centre(obj.box)[1] > 2 * self.s.still_move:
            self._fell.pop(obj.id, None)  # it went back up: picked up, not dropped
            self._held.pop(obj.id, None)
            return None
        recent = [b for ts, b in obj.history if ts >= t - self.s.still_seconds]
        start = centre(recent[0])
        still = all(abs(centre(b)[0] - start[0]) + abs(centre(b)[1] - start[1]) < self.s.still_move for b in recent)
        if still and centre(obj.box)[1] >= self.s.low_line:
            self._reported.add(obj.id)
            return events.ObjectDropped(label=obj.label.replace("cell phone", "phone"), where="on the floor",
                                        source="camera")  # fmt: skip
        return None


def device_on_room_empty(present: bool, empty_since: float | None, t: float, device: str, watts: float,
                         after_seconds: float = 120) -> events.DeviceOnRoomEmpty | None:  # fmt: skip
    """The plug reports watts; the camera says nobody's there. Both for `after_seconds`: the device was left on."""
    if present or empty_since is None or watts < 5 or t - empty_since < after_seconds:
        return None
    return events.DeviceOnRoomEmpty(device=device, watts=watts, empty_for=round(t - empty_since), source="camera")
