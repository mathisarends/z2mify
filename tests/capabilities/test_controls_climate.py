import asyncio

import pytest
from pydantic import TypeAdapter

from tests.conftest import AT, load_fixture
from z2mify import (
    AnyEvent,
    CapabilityNotSupported,
    CapabilityNotWritable,
    Climate,
    ClimateState,
    InvalidCommand,
    RawFeature,
    StateReported,
    Temperature,
    ValueChanged,
)
from z2mify.testing import FakeZ2M, numeric

THERMOSTAT = "office/thermostat"
ZONES = "office/zones"


@pytest.fixture
def climate_bridge() -> FakeZ2M:
    return FakeZ2M(devices=load_fixture("climate.json"), cache_state=False)


async def test_heating_and_mode_commands_reach_another_client(
    climate_bridge: FakeZ2M,
) -> None:
    async with climate_bridge.client() as writer, climate_bridge.client() as reader:
        assert reader.devices.with_capability(Climate).names == [THERMOSTAT, ZONES]
        device = writer.device(THERMOSTAT)
        assert not device.has(Temperature)
        climate = device.climate
        assert climate.value == ClimateState()
        assert climate.heating_setpoint is not None
        assert climate.heating_setpoint.value_step == 0.5
        stream = reader.events(Climate, device=THERMOSTAT)
        await climate.set_temperature(21.5, confirm=True)
        await climate.set_mode("heat", confirm=True)
        await reader.sync()
    events = [event async for event in stream if isinstance(event, ValueChanged)]
    assert [event.new for event in events] == [
        ClimateState(target_temperature=21.5),
        ClimateState(target_temperature=21.5, system_mode="heat"),
    ]
    assert climate_bridge.commands == [
        (THERMOSTAT, "set", {"occupied_heating_setpoint": 21.5}),
        (THERMOSTAT, "set", {"system_mode": "heat"}),
    ]


async def test_climate_partial_reports_and_json_snapshots(
    climate_bridge: FakeZ2M,
) -> None:
    async with climate_bridge.client(clock=lambda: AT) as client:
        changes = client.events(Climate)
        raw = client.events(RawFeature)
        reports = client.events(StateReported)
        await climate_bridge.report(
            THERMOSTAT, {"local_temperature": 19, "running_state": "heat"}
        )
        await climate_bridge.report(THERMOSTAT, {"offset": 1})
        await climate_bridge.report(THERMOSTAT, {"running_state": "idle"})
        await climate_bridge.report(
            THERMOSTAT, {"local_temperature": True, "running_state": 3}
        )
        device = client.device(THERMOSTAT)
        assert device.climate.local_temperature is None
        assert device.climate.running_state is None
        assert device.feature("offset").value == 1
    first, second, last = [e async for e in changes]
    assert isinstance(second, ValueChanged)
    assert isinstance(last, ValueChanged)
    assert second.new == ClimateState(local_temperature=19, running_state="idle")
    assert last.new == ClimateState()
    assert [e.capability.name async for e in raw if isinstance(e, ValueChanged)] == [
        "local_temperature",
        "running_state",
        "offset",
        "running_state",
        "local_temperature",
        "running_state",
    ]
    async with asyncio.timeout(1):
        report = await anext(reports)
    assert isinstance(report, StateReported)
    assert report.value(Climate) == ClimateState(
        local_temperature=19, running_state="heat"
    )
    restored = TypeAdapter(AnyEvent).validate_json(first.model_dump_json())
    assert isinstance(restored, ValueChanged)
    assert isinstance(restored.old, ClimateState)
    assert isinstance(restored.new, ClimateState)
    assert restored.new == report.value(Climate) == restored.device.climate.value
    assert restored.capability.updated_at == AT
    assert restored.model_dump(mode="json") == first.model_dump(mode="json")


async def test_climate_uses_advertised_endpoint_keys(climate_bridge: FakeZ2M) -> None:
    async with climate_bridge.client() as client:
        zones = client.device(ZONES)
        with pytest.raises(CapabilityNotSupported, match="endpoints"):
            _ = zones.climate
        west = zones.get(Climate, "west")
        await west.set_temperature(20, confirm=True)
        await west.set_cooling_temperature(25, confirm=True)
        await west.set_fan_mode("auto", confirm=True)
        await west.set_preset("eco", confirm=True)
        assert west.value == ClimateState(
            target_temperature=20, cooling_temperature=25, fan_mode="auto", preset="eco"
        )
        east = zones.climates["east"]
        assert east.target_temperature is None
        with pytest.raises(CapabilityNotWritable):
            await east.set_temperature(21)
        with pytest.raises(CapabilityNotWritable):
            await east.set_cooling_temperature(21)
    assert climate_bridge.commands == [
        (ZONES, "set", {"target_west": 20}),
        (ZONES, "set", {"cool_west": 25}),
        (ZONES, "set", {"fan_west": "auto"}),
        (ZONES, "set", {"preset_west": "eco"}),
    ]


async def test_occupied_heating_setpoint_takes_priority_over_current() -> None:
    bridge = FakeZ2M()
    bridge.add_device(
        THERMOSTAT,
        exposes=[
            {
                "type": "climate",
                "features": [
                    numeric("occupied_heating_setpoint", access=3),
                    numeric("current_heating_setpoint", access=3),
                    {
                        "type": "enum",
                        "name": "local_temperature",
                        "property": "status",
                        "values": ["ok"],
                    },
                ],
            }
        ],
    )
    async with bridge.client() as client:
        device = client.device(THERMOSTAT)
        await device.climate.set_temperature(21)
        assert device.climate.local_sensor is None
        assert device.has_feature("status")
    assert bridge.commands == [(THERMOSTAT, "set", {"occupied_heating_setpoint": 21})]


@pytest.mark.parametrize("temperature", [4, 30.5, 21.2, float("nan")])
async def test_thermostat_rejects_invalid_setpoints(
    climate_bridge: FakeZ2M, temperature: float
) -> None:
    async with climate_bridge.client() as client:
        with pytest.raises(InvalidCommand, match="occupied_heating_setpoint"):
            await client.device(THERMOSTAT).climate.set_temperature(temperature)
    assert climate_bridge.commands == []


async def test_thermostat_rejects_unknown_mode(climate_bridge: FakeZ2M) -> None:
    async with climate_bridge.client() as client:
        with pytest.raises(InvalidCommand, match="system_mode"):
            await client.device(THERMOSTAT).climate.set_mode("cool")
    assert climate_bridge.commands == []
