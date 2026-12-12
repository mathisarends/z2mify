import pytest
from pydantic import TypeAdapter

from tests.conftest import AT, load_fixture
from z2mify import (
    CO2,
    PM10,
    PM25,
    VOC,
    AnyEvent,
    BatteryLow,
    CarbonMonoxide,
    Gas,
    Humidity,
    RawFeature,
    Smoke,
    SoilMoisture,
    StateReported,
    Tamper,
    ValueChanged,
    VOCIndex,
    WaterLeak,
)
from z2mify.testing import FakeZ2M, numeric


@pytest.fixture
def sensor_bridge() -> FakeZ2M:
    return FakeZ2M(devices=load_fixture("sensors.json"), cache_state=False)


async def test_filters_air_quality_by_measurement(sensor_bridge: FakeZ2M) -> None:
    async with sensor_bridge.client(clock=lambda: AT) as client:
        (air,) = client.devices.with_capability(Humidity).with_capability(CO2)
        assert air.name == "office/air"
        stream = client.events(CO2, VOC, VOCIndex, PM25, PM10, room="office")
        await sensor_bridge.report(
            air.name, {"humidity": 70, "co2": 520, "voc": 34, "voc_index": 81}
        )
        await sensor_bridge.report(air.name, {"pm25": 2.5, "pm10": 3})
        assert (air.co2.value, air.co2.unit, air.co2.updated_at) == (520.0, "ppm", AT)
        assert (air.voc.value, air.voc.unit, air.voc_index.value) == (34, "ppb", 81)
        assert (air.pm25.value, air.pm10.value) == (2.5, 3.0)
    events = [event async for event in stream]
    adapter = TypeAdapter(list[AnyEvent])
    restored = adapter.validate_json(adapter.dump_json(events))
    assert [
        (type(e.capability), e.new) for e in restored if isinstance(e, ValueChanged)
    ] == [(CO2, 520), (VOC, 34), (VOCIndex, 81), (PM25, 2.5), (PM10, 3)]


async def test_soil_moisture_is_distinct_from_humidity(sensor_bridge: FakeZ2M) -> None:
    async with sensor_bridge.client() as client:
        (plant,) = client.devices.with_capability(SoilMoisture)
        assert not plant.has(Humidity)
        assert (plant.soil_moisture.key, plant.soil_moisture.value_max) == (
            "moisture",
            100,
        )
        stream = client.events(StateReported, device=plant)
        await sensor_bridge.report(plant.name, {"moisture": 42, "battery_low": False})
        await sensor_bridge.report(plant.name, {"battery_low": True})
        assert plant.battery_low.value is True
    first, second = [e async for e in stream if isinstance(e, StateReported)]
    assert first.reading(BatteryLow) is False
    assert first.reading(SoilMoisture) == second.value(SoilMoisture) == 42
    assert second.reading(SoilMoisture) is None


async def test_binary_alerts_respect_the_declared_values(
    sensor_bridge: FakeZ2M,
) -> None:
    async with sensor_bridge.client() as client:
        device = client.device("basement/alerts")
        stream = client.events(WaterLeak, Smoke, CarbonMonoxide, Gas, Tamper)
        await sensor_bridge.report(
            device.name,
            {
                "water_leak": True,
                "smoke": False,
                "carbon_monoxide": True,
                "gas": False,
                "tamper": 1,
            },
        )
        assert device.water_leak.value is True
        assert device.smoke.value is False
        assert device.carbon_monoxide.value is True
        assert device.gas.value is False
        assert device.tamper.value is True
        await sensor_bridge.report(device.name, {"tamper": True})
        assert device.tamper.value is None
    assert [
        (type(e.capability), e.new) async for e in stream if isinstance(e, ValueChanged)
    ] == [
        (WaterLeak, True),
        (Smoke, False),
        (CarbonMonoxide, True),
        (Gas, False),
        (Tamper, True),
        (Tamper, None),
    ]


async def test_numeric_gas_readings_do_not_become_alarm_flags() -> None:
    fake = FakeZ2M()
    fake.add_device("air", exposes=[numeric("gas", unit="ppm")])
    async with fake.client() as client:
        await fake.report("air", {"gas": 1})
        device = client.device("air")
        assert not device.has(Gas)
        assert device.get(RawFeature).value == 1
