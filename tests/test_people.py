"""The people store (people.py): enroll, recognise, forget, calibrate. Synthetic embeddings only: never anyone's
real face or voice."""

import numpy as np
import pytest

from sommus import people
from sommus.people import People

DIM = 128


def person(rng, spread=0.35):
    """A synthetic identity: a centre, and samples around it (cosine to the centre ~0.94 at this spread)."""
    centre = rng.normal(size=DIM)

    def sample():
        return centre / np.linalg.norm(centre) + rng.normal(size=DIM) * spread / np.sqrt(DIM)

    return sample


@pytest.fixture
def rng():
    return np.random.default_rng(15)


def test_enroll_recognise_and_forget(tmp_path, rng):
    sister, friend, stranger = person(rng), person(rng), person(rng)
    store = People(tmp_path / "people")
    store.enroll("Didi", level="known", face=sister(), aliases=["sister"])
    store.enroll("Raj", level="guest", face=friend())
    seen = store.recognize(face=sister())
    assert seen.known and seen.person.name == "Didi" and seen.kind == "face"
    assert store.find("my sister").name == "Didi"
    assert not store.recognize(face=stranger()).known

    again = People(tmp_path / "people")  # survives a restart
    assert again.recognize(face=friend()).person.level == "guest"
    assert again.forget("my sister").name == "Didi"
    assert not again.recognize(face=sister()).known
    assert not list((tmp_path / "people").glob(f"{seen.person.id}.npz"))  # every vector gone


def test_face_and_voice_must_agree(tmp_path, rng):
    a, b = person(rng), person(rng)
    va, vb = person(rng), person(rng)
    store = People(tmp_path)
    store.enroll("A", face=a(), voice=va())
    store.enroll("B", face=b(), voice=vb())
    assert store.recognize(face=a(), voice=va()).person.name == "A"
    assert store.recognize(face=a(), voice=va()).kind == "both"
    assert not store.recognize(face=a(), voice=vb()).known  # A's face with B's voice: trust neither


def test_samples_are_capped_and_keep_learning(tmp_path, rng):
    a = person(rng)
    store = People(tmp_path)
    p = store.enroll("A", face=a())
    for _ in range(people.MAX_SAMPLES + 5):
        store.confirm(p, face=a())
    assert len(store.samples(p, "face")) == people.MAX_SAMPLES


def test_calibration_keeps_strangers_out_at_the_target_rate(tmp_path, rng):
    identities = [person(rng) for _ in range(5)]
    store = People(tmp_path)
    for i, ident in enumerate(identities):
        for _ in range(6):
            store.enroll(f"P{i}", face=ident())
    negatives = [person(rng)() for _ in range(200)]
    result = store.calibrate("face", negatives=negatives, target_far=0.01)
    assert result.threshold is not None and result.far <= 0.01
    assert result.frr <= 0.05, result.describe()
    # held-out: new strangers stay strangers, new sightings of enrolled people are known
    fresh_strangers = [person(rng)() for _ in range(200)]
    accepted = sum(store.recognize(face=f).known for f in fresh_strangers)
    found = sum(store.recognize(face=ident()).known for ident in identities for _ in range(20))
    assert accepted <= 6 and found >= 95


def test_too_little_data_does_not_move_the_threshold(tmp_path, rng):
    store = People(tmp_path)
    store.enroll("A", face=person(rng)())
    before = store.thresholds["face"]
    assert store.calibrate("face").threshold is None and store.thresholds["face"] == before


@pytest.mark.parametrize(
    ("level", "tool", "ok"),
    [
        ("guest", "media_control", True),
        ("guest", "plug_off", True),
        ("guest", "send_email", False),
        ("guest", "run_shell", False),
        ("guest", "read_file", False),
        ("guest", "send_message", False),
        ("known", "send_email", True),  # the PIN still guards it
        (None, "run_shell", True),
    ],
)
def test_guests_get_only_the_low_risk_tools(level, tool, ok):
    assert people.tool_allowed(level, tool) is ok


async def test_the_brain_refuses_a_guest_anything_personal(tmp_path):
    from fakes import FakeModel, build_node, config, text_reply, tool_call
    from mcp import Client

    from sommus.brain.loop import Brain, ToolFinished
    from sommus.brain.nodes import NodeHub
    from sommus.brain.permissions import Policy
    from sommus.brain.store import Store

    node, calls = build_node()
    async with NodeHub((), Policy()) as hub:
        await hub.add("test", Client(node))
        brain = Brain(config(tmp_path), hub, Store(tmp_path / "t.db"),
                      client=FakeModel(tool_call("peek", {}), text_reply("Can't, sorry.")))  # fmt: skip
        brain.speaker_level = "guest"
        events = [e async for e in brain.handle("read the thing", lambda n, a: True)]
    done = [e for e in events if isinstance(e, ToolFinished)][0]
    assert calls == [] and done.is_error and "Not for guests" in done.output
