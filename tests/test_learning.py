"""Learning on the spot (brain/learning.py): facts saved at once and confirmed, "what do you know about me",
"forget that", and corrections kept as training examples. No model calls."""

import json
import random
from dataclasses import replace

import pytest
from fakes import FakeModel, config, text_reply
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from sommus.brain import learning, memory
from sommus.brain.loop import Brain, TextDelta
from sommus.brain.nodes import NodeHub
from sommus.brain.permissions import Policy
from sommus.brain.store import Store


@pytest.mark.parametrize(
    ("said", "fact"),
    [
        ("remember that my gym days changed to Tuesday", "Jashan's gym days changed to Tuesday"),
        ("Hey Sommus, remember my sister is called Didi", "Jashan's sister is called Didi"),
        ("remember I usually go to bed at 1", "Jashan usually goes to bed at 1"),
        ("note that I prefer tea over coffee", "Jashan prefers tea over coffee"),
        ("keep in mind I study better at night", "Jashan studies better at night"),
        ("remember I'm allergic to peanuts", "Jashan is allergic to peanuts"),
        ("from now on call me J", "From now on, call Jashan J"),
        ("I don't like it when you read out links", "Jashan doesn't like it when you read out links"),
        ("I hate when you talk so much", "Jashan doesn't like it when you talk so much"),
    ],
)
def test_a_clear_fact_is_kept_in_the_third_person(said, fact):
    assert learning.fact_from(said) == fact


@pytest.mark.parametrize(
    "said",
    [
        "remember to buy milk",  # a reminder
        "remind me to call home",
        "do you remember what I said",
        "remember when we talked about physics",
        "remember that",
        "remember this?",
        "I don't like this song",  # about the song, not about Sommus
        "from now on?",
        "turn the volume down",
        "what's my schedule",
    ],
)
def test_anything_else_is_not_a_fact(said):
    assert learning.fact_from(said) is None


def test_the_got_it_varies_and_never_repeats_twice_in_a_row():
    learner = learning.Learner(rng=random.Random(4))
    said = [learner.confirm("Remembered: X.") for _ in range(12)]
    assert all(a != b for a, b in zip(said, said[1:], strict=False))
    assert set(said) <= set(learning.ACKS) and learner.last == "X"


def test_what_i_know_is_short_out_loud_and_complete_in_writing():
    listing = "\n".join(f"- fact {i}" for i in range(9))
    listing += "\n\nDiary follow-ups:\n- Ask how the midterm went (from Mon)"
    spoken = learning.say_known(listing, spoken=True)
    written = learning.say_known(listing, spoken=False)
    assert spoken.startswith("The latest things I know: fact 8; fact 7") and "3 more" in spoken
    assert "midterm" not in written and written.count("\n- ") == 9
    assert learning.say_known("Nothing remembered yet.", spoken=True).startswith("Nothing yet")


@pytest.mark.parametrize("said", ["no, I meant the other tab", "No no, that's not what I asked", "nope, the other one"])
def test_corrections_are_recognised(said):
    assert learning.is_correction(said)


@pytest.mark.parametrize("said", ["no thanks", "nothing", "no", "not now"])
def test_a_plain_no_is_not_a_correction(said):
    assert not learning.is_correction(said)


def memory_node(path):
    node = MCPServer("vault", log_level="WARNING")

    @node.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False), structured_output=False)
    def remember(fact: str) -> str:
        """Save a fact."""
        return memory.remember(path, fact)

    @node.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False), structured_output=False)
    def forget(words: str) -> str:
        """Forget a fact."""
        return memory.forget(path, words)

    @node.tool(annotations=ToolAnnotations(read_only_hint=True), structured_output=False)
    def list_memories() -> str:
        """List facts."""
        known = memory.facts(path)
        return "\n".join(f"- {f}" for f in known) if known else "Nothing remembered yet."

    return node


async def said(brain, text):
    events = [e async for e in brain.handle(text, None)]
    return "".join(e.text for e in events if isinstance(e, TextDelta))


async def test_learning_through_the_brain_costs_nothing_and_is_in_the_next_prompt(tmp_path):
    path = tmp_path / "Memory.md"
    cfg = replace(config(tmp_path), memory_path=path)
    async with NodeHub((), Policy()) as hub:
        await hub.add("vault", Client(memory_node(path)))
        model = FakeModel(text_reply("Tuesday and Thursday, at 7."))
        brain = Brain(cfg, hub, Store(tmp_path / "t.db"), client=model)
        brain.learner.rng = random.Random(0)

        reply = await said(brain, "remember that my gym days changed to Tuesday and Thursday")
        assert reply in learning.ACKS and model.requests == []
        assert memory.facts(path) == ["Jashan's gym days changed to Tuesday and Thursday"]

        assert "gym days changed" in await said(brain, "what do you know about me")
        assert model.requests == []

        await said(brain, "when are my gym days?")  # the model sees the new fact from the very next turn
        assert "gym days changed to Tuesday and Thursday" in str(model.requests[0]["system"])

        assert await said(brain, "forget that") in learning.FORGOT
        assert memory.facts(path) == []
        assert len(model.requests) == 1


async def test_forget_that_with_nothing_learned_goes_to_the_model(tmp_path):
    path = tmp_path / "Memory.md"
    cfg = replace(config(tmp_path), memory_path=path)
    async with NodeHub((), Policy()) as hub:
        await hub.add("vault", Client(memory_node(path)))
        model = FakeModel(text_reply("Forget what, exactly?"))
        brain = Brain(cfg, hub, Store(tmp_path / "t.db"), client=model)
        await said(brain, "forget that")
        assert len(model.requests) == 1


async def test_a_correction_is_kept_as_a_training_example(tmp_path):
    cfg = replace(config(tmp_path), memory_path=tmp_path / "Memory.md")
    async with NodeHub((), Policy()) as hub:
        model = FakeModel(text_reply("Closed YouTube."), text_reply("Closed the Gmail tab instead."))
        brain = Brain(cfg, hub, Store(tmp_path / "t.db"), client=model)
        await said(brain, "close that tab")
        await said(brain, "no, I meant the Gmail one")
    rows = [json.loads(line) for line in (tmp_path / "training" / "corrections.jsonl").read_text().splitlines()]
    assert rows[0]["asked"] == "close that tab" and rows[0]["reply"] == "Closed YouTube."
    assert rows[0]["correction"] == "no, I meant the Gmail one"


@pytest.mark.parametrize("said", ["forget my sister", "forget my friend's face", "forget me"])
def test_forgetting_a_person_is_left_to_the_people_tools(said):
    assert learning.Learner().match(said) is None
