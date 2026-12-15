"""The event bus (events.py): typed events, subscribers, the rolling text log, a fake source. No hardware."""

from datetime import datetime, timedelta

from sommus import events
from sommus.events import EventBus, FakeSource, ObjectDropped, PersonEntered, PersonLeft, UnknownPersonEntered


async def test_subscribers_hear_their_kind_and_event_hears_everything():
    bus = EventBus()
    people, everything = [], []
    bus.subscribe(PersonEntered, people.append)
    bus.subscribe(events.Event, everything.append)
    await bus.publish(PersonEntered(name="Jashan", source="fake"))
    await bus.publish(ObjectDropped(label="glasses"))
    assert [e.kind for e in people] == ["PersonEntered"]
    assert [e.kind for e in everything] == ["PersonEntered", "ObjectDropped"]


async def test_a_failing_listener_never_stops_the_others():
    logged, heard = [], []
    bus = EventBus(log=logged.append)

    def broken(event):
        raise RuntimeError("bug")

    async def fine(event):
        heard.append(event)

    bus.subscribe(PersonLeft, broken)
    bus.subscribe(PersonLeft, fine)
    assert await bus.publish(PersonLeft(name="Jashan")) == 1
    assert len(heard) == 1 and "RuntimeError" in logged[0]


async def test_unsubscribe():
    bus = EventBus()
    heard = []
    stop = bus.subscribe(PersonEntered, heard.append)
    stop()
    stop()  # twice is fine
    await bus.publish(PersonEntered())
    assert heard == []


async def test_the_log_is_text_only_and_never_holds_a_picture():
    bus = EventBus()
    now = datetime(2026, 12, 15, 2, 0)
    await bus.publish(UnknownPersonEntered(visit_id="v1", seconds_seen=5, snapshot=b"\xff\xd8jpeg", at=now))
    await bus.publish(ObjectDropped(label="glasses", where="by the desk", at=now + timedelta(minutes=1)))
    text = bus.recent.summary(minutes=10, now=now + timedelta(minutes=2))
    assert "ObjectDropped (label=glasses, where=by the desk)" in text and "jpeg" not in text
    assert bus.recent.since(0.5, now + timedelta(minutes=2)) == []
    assert "Nothing noticed" in bus.recent.summary(1, now + timedelta(hours=1))


async def test_a_fake_source_replays_a_script():
    bus = EventBus()
    seen = await events.gather_events(bus)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    script = [(0, PersonEntered(name="Jashan")), (2.5, PersonLeft(name="Jashan"))]
    assert await FakeSource(bus, script, sleep=sleep).run() == 2
    assert [e.kind for e in seen] == ["PersonEntered", "PersonLeft"] and slept == [2.5]
