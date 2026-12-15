"""The decision step (attention.py): rules, the event mapping, and the labelled eval."""

import pytest

from sommus import attention, events
from sommus.attention import Route, Situation, decide


def test_the_labelled_eval_passes():
    result = attention.run_eval()
    assert result.total >= 50
    assert result.accuracy == 1.0, result.report()


@pytest.mark.parametrize(
    ("state", "route"),
    [
        ({}, Route.SPEAK),
        ({"night": True}, Route.TELEGRAM),
        ({"hard_sleep": True}, Route.DROP),
        ({"hard_sleep": True, "urgency": "critical"}, Route.TELEGRAM),
        ({"busy": True}, Route.TELEGRAM),
        ({"busy": True, "headphones": True}, Route.SPEAK),
        ({"guest_present": True, "personal": True}, Route.LATER),
        ({"urgency": "low", "conversation_open": True}, Route.LATER),
        ({"urgency": "low", "conversation_open": True, "ephemeral": True}, Route.DROP),
    ],
)
def test_rules(state, route):
    assert decide(Situation(**state)).route is route


def test_every_decision_says_why():
    assert decide(Situation(night=True)).why.startswith("night")


def test_events_carry_their_urgency_and_privacy():
    stove = attention.situation_for(events.DeviceOnRoomEmpty(device="Stove", watts=1500))
    fan = attention.situation_for(events.DeviceOnRoomEmpty(device="fan", watts=40), he_is_here=False)
    pills = attention.situation_for(events.SupplementDue(items=("fish oil",)), guest_present=True)
    hello = attention.situation_for(events.PersonEntered(name="Jashan"))
    assert stove.urgency == "critical" and fan.urgency == "normal" and not fan.he_is_here
    assert pills.personal and decide(pills).route is Route.LATER
    assert hello.ephemeral and hello.urgency == "low"
