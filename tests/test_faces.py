"""Learning a face and knowing who's at the desk (nodes/camera/presence.py). Made-up vectors only: no camera, no model,
nobody's face."""

import json

import numpy as np
import pytest

from sommus.nodes.camera import presence
from sommus.nodes.camera.faces import FULL_WIDTH, Face, quality_of, turn_of
from sommus.nodes.camera.presence import Pose, Presence
from sommus.people import MAX_SAMPLES, People

RNG = np.random.default_rng(7)


def person():
    v = RNG.normal(size=128)
    return v / np.linalg.norm(v)


HIM, FAMILY = person(), person()


def look(who=HIM, quality=0.9, turn=0.0, size=0.3, wobble=0.03):
    vector = who + RNG.normal(size=128) * wobble
    box = (0.5 - size / 2, 0.5 - size / 2, 0.5 + size / 2, 0.5 + size / 2)
    return Face(box, quality, turn, vector / np.linalg.norm(vector), np.zeros((112, 112, 3), np.uint8))


class Kept:
    def __init__(self):
        self.times = []

    def maybe(self, face, t):
        self.times.append(t)


@pytest.fixture
def people(tmp_path):
    people = People(tmp_path / "people")
    people.learn_faces("Jashan", [look().vector for _ in range(12)])
    return people


def learn(faces_at, poses, seconds=200):
    told = []
    frames = ((i / 6, i / 6) for i in range(seconds * 6))  # the "frame" is just the time
    return presence.learn(frames, faces_at, told.append, poses), told


def test_it_takes_a_few_looks_per_pose_and_says_what_to_do():
    poses = (Pose("front", looks=4), Pose("left", 1), Pose("right", -1))
    turned = iter([0.0] * 4 + [0.3] * 3 + [-0.3] * 3)
    looks, told = learn(lambda _f: [look(turn=next(turned))], poses)
    assert [round(k.turn, 1) for k in looks] == [0.0] * 4 + [0.3] * 3 + [-0.3] * 3
    assert [t for t in told if t in ("front", "left", "right")] == ["front", "left", "right"]


def test_a_pose_he_cant_do_is_skipped_not_waited_for_forever():
    looks, told = learn(lambda _f: [look(turn=0.0)], (Pose("left", 1), Pose("front")), seconds=60)
    assert len(looks) == 3 and told[0] == "left" and "  a bit further" in told and told[-1] == "  got 3"


@pytest.mark.parametrize(
    ("faces", "why"),
    [
        ([], "can't see a face"),
        ([look(), look(FAMILY, size=0.25)], "someone else"),
        ([look(quality=0.4)], "too far, too dark"),
        ([look(turn=0.8)], "face me"),
        ([look(), look(FAMILY, size=0.05)], ""),  # someone far behind him doesn't matter
    ],
)
def test_what_is_wrong_with_a_frame(faces, why):
    said = presence.why_not(faces, Pose("front"))
    assert why in said and bool(said) == bool(why)


def test_someone_leaning_in_while_learning_isnt_learnt_as_him():
    order = iter([HIM, HIM, FAMILY, HIM, HIM])
    looks, told = learn(lambda _f: [look(next(order))], (Pose("front", looks=4),))
    assert all(k.vector @ HIM > 0.8 for k in looks) and "  that doesn't look like the same person" in told


def test_new_looks_replace_the_old_and_his_voice_stays(people):
    voice = np.ones(256)
    people.enroll("Jashan", level="owner", voice=voice)
    me = people.learn_faces("Jashan", [look().vector for _ in range(30)])
    again = People(people.folder)
    assert len(again.samples(me, "face")) == MAX_SAMPLES and len(again.samples(me, "voice")) == 1
    assert again.find("Jashan").level == "owner"
    again.forget_faces("Jashan")
    assert again.samples(me, "face") == [] and len(People(people.folder).samples(me, "voice")) == 1
    with pytest.raises(ValueError):
        again.learn_faces("Jashan", [])


def test_he_arrives_on_the_second_look_and_leaves_after_two_minutes(people):
    here = Presence(people)
    assert here.feed(0, [look()]) == []
    assert here.feed(1, [look()]) == [("arrived", "Jashan")]
    assert here.feed(60, []) == [] and "Jashan" in here.since  # looking down isn't leaving
    assert here.feed(122, []) == [("left", "Jashan")]


def test_other_people_are_only_counted_and_never_kept(people):
    kept = Kept()
    here = Presence(people, kept, "Jashan")
    for t in range(5):
        assert here.feed(t, [look(FAMILY)]) == []
    assert here.others == 1 and here.since == {} and kept.times == []
    here.feed(6, [look(FAMILY, quality=0.2)])
    assert here.others == 0  # a blur isn't a stranger
    here.feed(7, [look(), look(FAMILY)])
    assert kept.times == [7] and here.others == 1  # his picture only


def test_one_picture_per_ten_minutes(tmp_path):
    pictures = presence.Pictures(tmp_path / "faces")
    pictures.keep = lambda face, kind: saved.append(kind)
    saved = []
    for t in range(0, 1300, 10):
        pictures.maybe(look(), t)
    assert saved == ["seen"] * 3


def test_whos_here_is_only_answered_from_a_fresh_file(people, tmp_path):
    path = tmp_path / "presence.json"
    assert presence.read(path) == presence.CAMERA_OFF
    here = Presence(people)
    presence.write(path, here, 0, now=1000)
    assert presence.read(path, now=1005) == presence.NOBODY
    here.feed(10, [look(), look(FAMILY)])
    here.feed(11, [look(), look(FAMILY)])
    presence.write(path, here, 11, now=1011)
    said = presence.read(path, now=1012)
    assert said.startswith("At the Mac: Jashan (since ") and "1 other person I don't know" in said
    assert presence.read(path, now=1011 + presence.STALE + 1) == presence.CAMERA_OFF
    assert set(json.loads(path.read_text())) == {"at", "others", "people"}  # no numbers, no picture


def test_watching_keeps_the_file_and_removes_it_after(people, tmp_path, monkeypatch):
    path, seen = tmp_path / "presence.json", []
    monkeypatch.setattr("sommus.nodes.camera.frames.frames", lambda *_a, **_k: ((float(t), t) for t in range(5)))

    def changed(what, name):
        seen.append((what, name))

    def stop():
        seen.append(path.exists())
        return len(seen) > 4

    presence.watch(0, lambda _f: [look()], Presence(people), path, changed=changed, stop=stop)
    assert ("arrived", "Jashan") in seen and True in seen
    assert not path.exists()


def test_which_way_a_face_points_and_how_good_a_look_is():
    front = np.array([[30, 40], [70, 40], [50, 60], [35, 80], [65, 80]], float)
    his_left = front + [[0, 0], [0, 0], [12, 0], [0, 0], [0, 0]]  # his left is the right of the picture
    assert turn_of(front) == pytest.approx(0) and turn_of(his_left) > 0.5
    assert quality_of(0.95, FULL_WIDTH * 2, 0, 500) == 0.95
    assert quality_of(0.95, 20, 0, 500) < 0.3 and quality_of(0.95, 200, 0, 5) < 0.1
    assert quality_of(0.95, 200, 0.9, 500) < 0.5


def test_the_command_line_side_learns_and_refuses_too_few(people, tmp_path, monkeypatch):
    from sommus.interfaces import cli

    class Pics:
        kept = 0

        def keep(self, face, kind):
            self.kept += 1

    few, enough = [look() for _ in range(5)], [look() for _ in range(12)]
    before = people.samples(people.find("Jashan"), "face")
    monkeypatch.setattr(presence, "learn", lambda *_a: few)
    assert not cli.learn_face("Jashan", people, Pics(), None, None)
    assert np.allclose(people.samples(people.find("Jashan"), "face"), before)
    monkeypatch.setattr(presence, "learn", lambda *_a: enough)
    pics = Pics()
    assert cli.learn_face("Jashan", people, pics, None, None) and pics.kept == 12
    cli.test_face(people, iter([(0.0, 0), (1.0, 1), (99.0, 2)]), lambda _f: [look(), look(FAMILY)])


async def test_away_only_when_the_camera_says_so():
    from types import SimpleNamespace

    from sommus.herald import Herald

    async def away(text, error=False, reachable=True):
        async def call_on(_node, _tool, _args):
            return SimpleNamespace(text=text, is_error=error)

        hub = SimpleNamespace(call_on=call_on, reachable=lambda _n: reachable)
        return await Herald(hub, None, {}).away()

    assert await away(presence.NOBODY)
    assert not await away(presence.CAMERA_OFF)
    assert not await away("At the Mac: Jashan (since 9:00 AM).")
    assert not await away("unknown tool who_is_here", error=True)
    assert not await away(presence.NOBODY, reachable=False)
