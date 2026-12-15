"""Supplements as events (task 5): the kitchen or a meal is the moment, attention decides how. Fake events only."""

from datetime import datetime

import pytest

from sommus import attention, events, supplements

SLOTS = [
    {"name": "morning", "at": "10:00", "items": ["multivitamin", "hair gummies"]},
    {"name": "dinner", "at": "18:00", "items": ["fish oil", "k2+d3"]},
]
LOG = "| date | time | item | note |\n|---|---|---|---|\n| 2026-12-15 | 09:40 | hair gummies | |\n"


class Kitchen:
    def __init__(self, at=datetime(2026, 12, 15, 11, 0), events_on=True, **state):
        self.bus = events.EventBus()
        self.said: list[tuple[str, str]] = []
        self.watcher = supplements.SupplementWatcher(
            self.bus, {"events": events_on, "slots": SLOTS}, read_log=lambda: LOG, clock=lambda: at
        )

        async def deliver(route, line, event):
            self.said.append((route.value, line))

        self.responder = attention.Responder(self.bus, lambda: state, deliver, log=lambda _l: None)


async def test_in_the_kitchen_it_says_what_is_missing_once():
    k = Kitchen()
    await k.bus.publish(events.EnteredRoom(room="kitchen"))
    await k.bus.publish(events.EnteredRoom(room="kitchen"))
    assert k.said == [("speak", "You're in the kitchen and haven't had your multivitamin yet.")]


async def test_dinner_items_wait_for_the_afternoon_and_a_meal():
    k = Kitchen(at=datetime(2026, 12, 15, 16, 30))
    await k.bus.publish(events.SatDownToEat())
    lines = [line for _, line in k.said]
    assert "You just sat down to eat and haven't had your fish oil and K2 and D3 yet." in lines


async def test_another_room_is_not_the_moment():
    k = Kitchen()
    await k.bus.publish(events.EnteredRoom(room="bedroom"))
    assert k.said == []


async def test_with_a_guest_it_waits_and_in_class_it_goes_to_telegram():
    guest = Kitchen(guest_present=True)
    await guest.bus.publish(events.EnteredRoom(room="kitchen"))
    assert guest.said == [] and guest.responder.take_later() == [
        "You're in the kitchen and haven't had your multivitamin yet."
    ]
    assert guest.responder.take_later() == []
    night = Kitchen(night=True)
    await night.bus.publish(events.EnteredRoom(room="kitchen"))
    assert night.said[0][0] == "telegram"


async def test_off_by_default():
    k = Kitchen(events_on=False)
    await k.bus.publish(events.EnteredRoom(room="kitchen"))
    assert k.said == []


@pytest.mark.parametrize(
    ("event", "line"),
    [
        (events.ObjectDropped(label="glasses"), "Hey, you dropped your glasses."),
        (events.DeviceOnRoomEmpty(device="fan"), "You left the fan on."),
        (events.PersonEntered(name="Didi"), "Welcome back, Didi."),
        (events.PersonLeft(name="Didi"), ""),
    ],
)
def test_what_a_person_would_say(event, line):
    assert attention.line_for(event) == line


async def test_the_server_skips_clock_slots_once_events_are_on(tmp_path, monkeypatch):
    from fakes import config as test_config

    from sommus import config
    from sommus.brain.nodes import NodeHub
    from sommus.brain.permissions import Policy
    from sommus.brain.store import Store
    from sommus.server import Phone, Server

    settings = {"enabled": True, "events": True, "slots": SLOTS, "window_minutes": 600}
    real = config.section
    monkeypatch.setattr(config, "section", lambda name: settings if name == "supplements" else real(name))
    monkeypatch.setenv("SOMMUS_VAULT_PATH", str(tmp_path))
    (tmp_path / "Nutrition").mkdir()
    (tmp_path / "Nutrition" / "Supplement Log.md").write_text(LOG)
    async with NodeHub((), Policy()) as hub:
        sommus = Server(test_config(tmp_path), hub, Store(tmp_path / "t.db"), Phone(), log=lambda _l: None)
        told = []

        async def deliver(text, spoken, now, **kw):
            told.append(text)
            return False

        async def free(now):
            return ""

        sommus.herald.deliver, sommus.busy = deliver, free
        await sommus.supplement_nudges(datetime(2026, 12, 15, 11, 0).astimezone())
        assert told == []
        settings["clock_too"] = True
        await sommus.supplement_nudges(datetime(2026, 12, 15, 11, 0).astimezone())
        assert told and "multivitamin" in told[0]
