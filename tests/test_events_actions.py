import asyncio
from datetime import timedelta
from typing import Any

import pytest
from pydantic import TypeAdapter

from tests.conftest import AT
from z2mify import Action, AnyEvent, Decoder, RawFeature, StateReported, ValueChanged
from z2mify.testing import FakeZ2M

WALL = "kueche/wandschalter"


async def test_live_actions_repeat_independently_of_property_changes(
    bridge_devices: list[dict[str, Any]],
) -> None:
    fake = FakeZ2M(devices=bridge_devices)
    callbacks: list[AnyEvent] = []
    async with fake.client() as client:
        stream = client.events(Action, room="kueche")
        raw = client.events(RawFeature, device=WALL)
        client.on(Action, callbacks.append, device=WALL)
        await fake.report(WALL, {"action": "single_left", "action_step_size": 5})
        await fake.report(WALL, {"power": 10})
        await fake.report(WALL, {"action": "single_left"})
        await fake.report(WALL, {"action": "single_right"})
        await fake.report("flur/tuer", {"action": "other"})
    assert [event async for event in stream] == callbacks
    assert [event.action for event in callbacks if isinstance(event, Action)] == [
        "single_left",
        "single_left",
        "single_right",
    ]
    assert [event.new async for event in raw if isinstance(event, ValueChanged)] == [
        "single_left",
        "single_right",
    ]
    first, repeat, _ = callbacks
    assert isinstance(repeat, Action)
    assert repeat.payload == {"action": "single_left", "power": 10}
    restored = TypeAdapter(AnyEvent).validate_json(first.model_dump_json())
    assert isinstance(restored, Action)
    assert restored.payload == {"action": "single_left", "action_step_size": 5}
    assert restored.device.feature("action").value == "single_left"
    assert first.model_dump(mode="json") == restored.model_dump(mode="json")


async def test_custom_action_keys_are_transient_only_on_the_advertising_device() -> (
    None
):
    fake = FakeZ2M()
    fake.add_device(
        "remote",
        exposes=[
            {
                "type": "enum",
                "name": "action",
                "property": "gesture_left",
                "endpoint": "left",
                "access": 1,
                "values": ["hold"],
            }
        ],
    )
    fake.add_device("other")
    async with fake.client() as client:
        actions = client.events(Action)
        await fake.report("remote", {"gesture_left": "hold"})
        await fake.report("remote", {"battery": 75})
        await fake.report("other", {"gesture_left": "persistent"})
    assert [e.action async for e in actions if isinstance(e, Action)] == ["hold"]
    assert fake.state("remote") == {"battery": 75}
    assert fake.state("other") == {"gesture_left": "persistent"}


async def test_retained_action_does_not_trigger_on_connect_or_reconnect(
    bridge_devices: list[dict[str, Any]],
) -> None:
    fake = FakeZ2M(devices=bridge_devices)
    await fake.report(WALL, {"action": "single_left"})
    client = fake.client()
    stream = client.events(Action)
    reports = client.events(StateReported, device=WALL)
    async with client:
        await fake.report(WALL, {"action": "single_left"})
        await fake.drop_connections()
        async with asyncio.timeout(2):
            replay, live, reconnect = (
                await anext(reports),
                await anext(reports),
                await anext(reports),
            )
    assert [
        e.retained for e in (replay, live, reconnect) if isinstance(e, StateReported)
    ] == [True, False, True]
    assert [e.action async for e in stream if isinstance(e, Action)] == ["single_left"]


@pytest.mark.parametrize("value", [None, "", " ", 0, False, ["click"]])
async def test_action_resets_and_invalid_values_are_ignored(value: Any) -> None:
    fake = FakeZ2M()
    fake.add_device("remote")
    async with fake.client() as client:
        stream = client.events(Action)
        await fake.report("remote", {"action": value})
        await fake.report("remote", {"action": "hold"})
    assert [e.action async for e in stream if isinstance(e, Action)] == ["hold"]


def test_buffered_action_uses_the_advertised_property_endpoint_and_time() -> None:
    fake = FakeZ2M()
    fake.add_device(
        "remote",
        exposes=[
            {
                "type": "enum",
                "name": "action",
                "property": "action_left",
                "endpoint": "left",
                "access": 1,
                "values": ["hold"],
            }
        ],
    )
    (registry,) = fake.retained("zigbee2mqtt/bridge/devices")
    decoder = Decoder()
    payload = b'{"action_left":"hold","action_duration":2}'
    assert decoder.feed("zigbee2mqtt/remote", payload, at=AT) == []
    events = decoder.feed(
        registry.topic, registry.payload, at=AT + timedelta(seconds=5)
    )
    assert [type(e) for e in events[1:]] == [StateReported, ValueChanged, Action]
    match events[-1]:
        case Action(device, "hold", endpoint="left", key="action_left") as action:
            assert (device.name, action.at, action.payload["action_duration"]) == (
                "remote",
                AT,
                2,
            )
        case _:
            pytest.fail("Missing endpoint action")
