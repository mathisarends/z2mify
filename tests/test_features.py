import asyncio
from typing import Any

import pytest
from pydantic import TypeAdapter

from tests.conftest import AT
from z2mify import (
    Action,
    AnyEvent,
    AvailabilityChanged,
    CapabilityNotSupported,
    CapabilityNotWritable,
    EnumExpose,
    Fan,
    Feature,
    InvalidCommand,
    InvalidEventFilter,
    RawFeature,
    StateReported,
    Temperature,
    ValueChanged,
    Z2MError,
)
from z2mify.testing import FakeZ2M, binary, numeric

LAMP = "wohnzimmer/stehlampe"


async def test_features_cover_typed_and_raw_properties(
    bridge_devices: list[dict[str, Any]],
) -> None:
    fake = FakeZ2M(devices=bridge_devices)
    async with fake.client(clock=lambda: AT) as client:
        device = client.device(LAMP)
        assert client.devices.in_room("wohnzimmer").with_feature("color").names == [
            LAMP
        ]
        assert device.has_feature("brightness")
        assert "color" in device.features
        assert not device.has_feature("x")
        with pytest.raises(CapabilityNotSupported, match="hue"):
            device.feature("hue")
        effect = device.feature("effect")
        assert isinstance(effect.expose, EnumExpose)
        assert "blink" in effect.expose.values
        with pytest.raises(InvalidCommand, match="confirmation"):
            await effect.set("blink", confirm=True)
        await effect.set("blink")
        brightness = device.features["brightness"]
        assert isinstance(brightness, Feature)
        assert (brightness.value, brightness.updated_at) == (None, None)
        assert (brightness.writable, brightness.value_min, brightness.value_max) == (
            True,
            0,
            254,
        )
        await brightness.set(127, confirm=True)
        assert (brightness.value, brightness.updated_at) == (127, AT)
        assert device.light.brightness == 0.5
        await device.feature("color").refresh()
        await device.refresh()
    assert fake.commands[:3] == [
        (LAMP, "set", {"effect": "blink"}),
        (LAMP, "set", {"brightness": 127}),
        (LAMP, "get", {"color": ""}),
    ]
    assert set(fake.commands[3][2]) == {
        "state",
        "brightness",
        "color_temp",
        "color_temp_startup",
        "color",
        "power_on_behavior",
    }


@pytest.mark.parametrize("reported", [500, "warmest"])
async def test_numeric_preset_confirmation(
    bridge_devices: list[dict[str, Any]], reported: int | str
) -> None:
    fake = FakeZ2M(devices=bridge_devices, respond_to_commands=False)
    async with fake.client() as client, asyncio.TaskGroup() as tasks:
        feature = client.device(LAMP).feature("color_temp")
        confirmation = tasks.create_task(feature.set("warmest", confirm=True))
        await fake.settle()
        await fake.report(LAMP, {"color_temp": 150})
        assert not confirmation.done()
        await fake.report(LAMP, {"color_temp": reported})
        async with asyncio.timeout(1):
            await confirmation
    assert fake.commands == [(LAMP, "set", {"color_temp": "warmest"})]


@pytest.mark.parametrize(
    ("wanted", "wrong"), [(True, 1), (False, 0), (1, True), (0, False)]
)
async def test_confirmation_distinguishes_booleans_from_numbers(
    *, wanted: bool | int, wrong: bool | int
) -> None:
    fake = FakeZ2M(respond_to_commands=False)
    fake.add_device(
        "relay", exposes=[binary("enabled", value_on=wanted, value_off="off", access=3)]
    )
    async with fake.client() as client, asyncio.TaskGroup() as tasks:
        feature = client.device("relay").feature("enabled")
        confirmation = tasks.create_task(feature.set(wanted, confirm=True))
        await fake.settle()
        await fake.report("relay", {"enabled": wrong})
        assert not confirmation.done()
        await fake.report("relay", {"enabled": wanted})
        async with asyncio.timeout(1):
            await confirmation


async def test_feature_follows_renames_and_detaches_on_removal() -> None:
    fake = FakeZ2M()
    fake.add_device(
        "old",
        exposes=[
            {
                "type": "future",
                "endpoint": "left",
                "features": [
                    {
                        **numeric("level", access=7, unit="%", value_min=0.1),
                        "property": "custom",
                        "value_step": 0.2,
                    }
                ],
            }
        ],
    )
    async with fake.client() as client:
        level = client.device("old").feature("custom")
        assert (level.key, level.expose.endpoint, level.unit, level.value_step) == (
            "custom",
            "left",
            "%",
            0.2,
        )
        fake.rename_device("old", "new")
        await client.sync()
        await level.set(0.3, confirm=True)
        assert level.value == 0.3
        fake.remove_device("new")
        await client.sync()
        with pytest.raises(Z2MError, match="not attached"):
            await level.set(0.5)
    assert fake.commands == [("new", "set", {"custom": 0.3})]


@pytest.mark.parametrize("value", [True, 0.4, "oops", float("nan"), float("inf")])
async def test_invalid_numeric_feature_writes_never_publish(value: Any) -> None:
    fake = FakeZ2M()
    fake.add_device("test", exposes=[{**numeric("level", access=3), "value_step": 0.5}])
    async with fake.client() as client:
        with pytest.raises(InvalidCommand, match="level"):
            await client.device("test").feature("level").set(value)
    assert fake.commands == []


async def test_feature_checks_read_and_write_access() -> None:
    fake = FakeZ2M()
    fake.add_device("test", exposes=[numeric("temperature")])
    async with fake.client() as client:
        sensor = client.device("test").feature("temperature")
        with pytest.raises(CapabilityNotWritable):
            await sensor.set(23)
        with pytest.raises(CapabilityNotSupported, match="/get"):
            await sensor.refresh()
    assert fake.commands == []


async def test_feature_filters_reports_and_preserves_snapshots() -> None:
    fake = FakeZ2M(cache_state=False)
    fake.add_device("a/device", exposes=[numeric("co2", unit="ppm")])
    fake.add_device("b/device", exposes=[numeric("co2")])
    seen: list[AnyEvent] = []
    async with fake.client() as client:
        stream = client.events(feature="co2", room="a")
        client.on(StateReported, seen.append, feature="co2", device="a/device")
        await fake.report("b/device", {"co2": 1})
        await fake.report("a/device", {"co2": 450})
        await fake.report("a/device", {"other": 2})
        await fake.report("a/device", {"co2": 450})
        await fake.report("a/device", {"co2": None})
        with pytest.raises(InvalidEventFilter, match="StateReported"):
            client.events(AvailabilityChanged, feature="co2")
    assert [event async for event in stream] == seen
    assert [e.payload for e in seen if isinstance(e, StateReported)] == [
        {"co2": 450},
        {"co2": 450},
        {"co2": None},
    ]
    restored = TypeAdapter(AnyEvent).validate_json(seen[0].model_dump_json())
    assert isinstance(restored, StateReported)
    feature = restored.device.feature("co2")
    assert (feature.value, feature.unit) == (450, "ppm")


async def test_feature_filters_the_changes_of_one_property() -> None:
    fake = FakeZ2M(cache_state=False)
    speed = {"type": "fan", "features": [numeric("speed", access=7)]}
    fake.add_device(
        "device",
        exposes=[numeric("formaldehyd"), numeric("temperature"), numeric("x"), speed],
    )
    async with fake.client() as client:
        raw = client.events(ValueChanged, feature="formaldehyd")
        typed = client.events(Temperature, feature="temperature")
        both = client.events(ValueChanged, StateReported, feature="speed")
        narrowed = client.events(RawFeature, feature="speed")
        left = client.events(Action, feature="action_left")
        await fake.report("device", {"formaldehyd": 3, "temperature": 20, "x": 1})
        await fake.report("device", {"formaldehyd": 3, "temperature": 21, "x": 2})
        await fake.report("device", {"formaldehyd": 4, "speed": 1, "action": "on"})

    changes = [(e.old, e.new) async for e in raw if isinstance(e, ValueChanged)]
    assert changes == [(None, 3), (3, 4)]
    assert [e.new async for e in typed if isinstance(e, ValueChanged)] == [20, 21]
    report, *speeds = [e async for e in both]
    assert isinstance(report, StateReported)
    assert [type(e.capability) for e in speeds if isinstance(e, ValueChanged)] == [
        Fan,
        RawFeature,
    ]
    assert len([e async for e in narrowed]) == 1
    assert [e async for e in left] == []
