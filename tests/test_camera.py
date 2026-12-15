"""The camera adapter's tracker and rules, on fake detections: no camera, no model, no frames kept."""

import pytest

from sommus import events
from sommus.nodes.camera.adapter import CameraAdapter
from sommus.nodes.camera.detector import Detection
from sommus.nodes.camera.rules import Rules, Settings, device_on_room_empty
from sommus.nodes.camera.tracks import Tracker, iou

PERSON = Detection("person", 0.9, (0.30, 0.10, 0.60, 0.95))


def phone_at(y, x=0.45):
    return Detection("cell phone", 0.8, (x - 0.03, y - 0.03, x + 0.03, y + 0.03))


def run(script, settings=None):
    """`script`: (time, detections) pairs → the events the rules publish."""
    tracker, rules, out = Tracker(), Rules(settings), []
    for t, found in script:
        out += rules.step(t, tracker.update(t, found))
    return out


def test_iou():
    assert iou((0, 0, 1, 1), (0, 0, 1, 1)) == 1.0 and iou((0, 0, 0.5, 0.5), (0.5, 0.5, 1, 1)) == 0.0


def test_the_same_thing_keeps_its_track():
    tracker = Tracker()
    first = tracker.update(0.0, [phone_at(0.5)])[0].id
    assert tracker.update(0.5, [phone_at(0.51)])[0].id == first


def test_someone_comes_in_and_leaves():
    script = [(t / 2, [PERSON]) for t in range(6)] + [(3 + t, []) for t in range(10)]
    kinds = [e.kind for e in run(script)]
    assert kinds == ["PersonEntered", "PersonLeft"]


def test_a_glimpse_is_not_someone_coming_in():
    assert run([(0.0, [PERSON]), (0.5, [])]) == []


def test_a_phone_dropped_from_his_hand_is_noticed():
    held = [(t * 0.5, [PERSON, phone_at(0.50)]) for t in range(4)]  # in his hand band
    fall = [(2.0, [PERSON, phone_at(0.62)]), (2.25, [PERSON, phone_at(0.80)]), (2.5, [PERSON, phone_at(0.92)])]
    lying = [(2.5 + t * 0.5, [PERSON, phone_at(0.92)]) for t in range(1, 6)]
    found = [e for e in run(held + fall + lying) if isinstance(e, events.ObjectDropped)]
    assert len(found) == 1 and found[0].label == "phone" and found[0].where == "on the floor"


def test_a_phone_put_down_slowly_is_not_a_drop():
    slow = [(t * 0.5, [PERSON, phone_at(0.50 + 0.03 * t)]) for t in range(15)]
    assert not [e for e in run(slow) if isinstance(e, events.ObjectDropped)]


def test_a_phone_that_falls_and_is_picked_up_is_not_a_drop():
    held = [(t * 0.5, [PERSON, phone_at(0.50)]) for t in range(3)]
    fall = [(1.5, [PERSON, phone_at(0.70)]), (1.75, [PERSON, phone_at(0.90)])]
    back = [(2.0 + t * 0.25, [PERSON, phone_at(0.90 - 0.1 * t)]) for t in range(1, 5)]
    assert not [e for e in run(held + fall + back) if isinstance(e, events.ObjectDropped)]


def test_something_falling_nowhere_near_a_person_is_ignored():
    alone = [(t * 0.25, [phone_at(0.2 + 0.2 * t, x=0.9)]) for t in range(4)] + [
        (1 + t * 0.5, [phone_at(0.8, x=0.9)]) for t in range(1, 6)
    ]
    assert run(alone) == []


@pytest.mark.parametrize(
    ("present", "empty_since", "t", "watts", "fires"),
    [
        (False, 0.0, 200, 40, True),
        (True, None, 200, 40, False),
        (False, 0.0, 60, 40, False),
        (False, 0.0, 200, 1, False),
    ],
)
def test_a_device_left_on_in_an_empty_room(present, empty_since, t, watts, fires):
    event = device_on_room_empty(present, empty_since, t, "fan", watts)
    assert (event is not None) is fires
    if fires:
        assert event.device == "fan" and event.empty_for == 200


async def test_the_adapter_publishes_and_measures_and_can_be_switched_off():
    bus = events.EventBus()
    seen = await events.gather_events(bus)
    frames = iter([[PERSON]] * 6 + [[]] * 20)
    adapter = CameraAdapter(bus, detector=lambda frame: next(frames), rules=Rules(Settings(leave_seconds=3)))
    for i in range(26):
        await adapter.feed(i * 0.5, frame=None)
    assert [e.kind for e in seen] == ["PersonEntered", "PersonLeft"]
    assert adapter.stats.frames == 26 and adapter.stats.labels == {"person": 6}
    adapter.enabled = False
    assert await adapter.feed(99, None) == [] and adapter.stats.frames == 26


def test_frames_are_sampled_and_downscaled(tmp_path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    from sommus.nodes.camera.frames import frames

    path = tmp_path / "clip.mp4"
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 20, (1280, 720))
    for _ in range(40):
        out.write(np.zeros((720, 1280, 3), dtype=np.uint8))
    out.release()
    got = list(frames(str(path), fps=2, width=640))
    assert len(got) == 4 and got[0][1].shape[1] == 640
    with pytest.raises(RuntimeError):
        list(frames(str(tmp_path / "missing.mp4")))
