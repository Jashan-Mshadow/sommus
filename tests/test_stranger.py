"""The stranger protocol (stranger.py), with fake events: no camera, no Telegram, no sound."""

import asyncio
from datetime import datetime, timedelta

import numpy as np
import pytest

from sommus.events import EventBus, UnknownPersonEntered
from sommus.people import People
from sommus.stranger import GREETING, Settings, StrangerProtocol, parse_button


class Room:
    def __init__(self, tmp_path, night=False, answer_seconds=60.0):
        self.said, self.photos, self.told, self.logged = [], [], [], []
        self.now = datetime(2026, 12, 15, 16, 0)
        self.bus = EventBus()
        self.people = People(tmp_path / "people")

        async def say(text):
            self.said.append(text)
            return True

        async def send_photo(jpeg, caption, buttons):
            self.photos.append((jpeg, caption, buttons))

        async def tell(text):
            self.told.append(text)

        self.protocol = StrangerProtocol(
            self.bus, self.people, say=say, send_photo=send_photo, tell=tell, night=lambda: night,
            settings=Settings(answer_seconds=answer_seconds), log=self.logged.append, clock=lambda: self.now,
        )  # fmt: skip


def face(seed):
    v = np.random.default_rng(seed).normal(size=64)
    return tuple(v / np.linalg.norm(v))


def visitor(seconds=6.0, quality=0.9, seed=1, visit="v1"):
    return UnknownPersonEntered(visit_id=visit, seconds_seen=seconds, face_quality=quality, face=face(seed),
                                snapshot=b"jpeg-bytes")  # fmt: skip


async def test_a_stranger_is_greeted_and_jashan_is_asked_with_a_snapshot(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    assert room.said == [GREETING]
    jpeg, caption, buttons = room.photos[0]
    assert jpeg == b"jpeg-bytes" and "I asked who they are" in caption
    assert [d for _, d in buttons[0]] == ["who:v1:known", "who:v1:guest", "who:v1:no"]


@pytest.mark.parametrize(("seconds", "quality"), [(1.0, 0.9), (6.0, 0.2)])
async def test_a_glimpse_or_a_blur_does_nothing(tmp_path, seconds, quality):
    room = Room(tmp_path)
    await room.bus.publish(visitor(seconds=seconds, quality=quality))
    assert room.said == [] and room.photos == []


async def test_at_night_nothing_is_said_out_loud_but_he_is_still_asked(tmp_path):
    room = Room(tmp_path, night=True)
    await room.bus.publish(visitor())
    assert room.said == [] and "I said nothing out loud" in room.photos[0][1]


async def test_known_enrolls_them_and_next_time_they_are_not_a_stranger(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    assert "remember them" in await room.protocol.answer(*parse_button("who:v1:known"))
    assert room.people.recognize(face=face(1)).known
    room.now += timedelta(hours=2)
    await room.bus.publish(visitor(visit="v2"))
    assert len(room.photos) == 1  # recognised: no second alarm


async def test_guest_gets_the_guest_level(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    assert "Guest it is" in await room.protocol.answer("v1", "guest")
    assert room.people.recognize(face=face(1)).person.level == "guest"


async def test_not_ok_or_no_answer_stays_quiet_and_enrolls_nobody(tmp_path):
    room = Room(tmp_path, answer_seconds=0.01)
    await room.bus.publish(visitor())
    await asyncio.sleep(0.05)
    assert room.protocol.visits["v1"].answer == "timeout"
    assert room.people.people == {}
    room2 = Room(tmp_path / "b")
    await room2.bus.publish(visitor())
    assert "stay quiet" in await room2.protocol.answer("v1", "no")
    assert room2.people.people == {} and room2.said == [GREETING]


async def test_the_same_stranger_is_not_greeted_twice_in_a_row(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    await room.bus.publish(visitor(visit="v2"))
    assert len(room.said) == 1


async def test_thats_my_friend_in_the_room_counts_as_known(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    reply = await room.protocol.heard("that's my sister Didi")
    assert reply and room.people.find("Didi") is not None
    assert room.told and "approved" in room.told[0]
    assert await room.protocol.heard("turn on the lights") is None


def test_buttons_parse():
    assert parse_button("who:v9:guest") == ("v9", "guest")
    assert parse_button("supp:took") is None and parse_button("who:v9:maybe") is None


async def test_whoever_is_remembered_hears_it_out_loud(tmp_path):
    room = Room(tmp_path)
    await room.bus.publish(visitor())
    await room.protocol.answer("v1", "known", "Didi")
    assert room.said[-1].startswith("Nice to meet you, Didi. I'll remember your face, only on this Mac.")


async def test_the_mac_tools_list_and_forget_people(tmp_path, monkeypatch, rng=None):
    from mcp import Client

    from sommus import config
    from sommus.nodes.laptop.server import server

    monkeypatch.setattr(config, "ROOT", tmp_path)
    People(tmp_path / "data" / "people").enroll("Didi", face=face(3), aliases=["sister"])
    async with Client(server) as client:
        listed = await client.call_tool("list_people", {})
        gone = await client.call_tool("forget_person", {"who": "my sister"})
        again = await client.call_tool("forget_person", {"who": "sister"})
    assert "Didi (sister): known" in listed.content[0].text
    assert "Forgot Didi" in gone.content[0].text and again.is_error
