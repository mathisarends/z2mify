from typing import Any

import pytest

from tests.conftest import AT
from z2mify import Climate, Illuminance, Light, PowerReading, RawFeature
from z2mify.capabilities import build_capabilities
from z2mify.exposes import Expose, parse_exposes
from z2mify.registry import Registry


@pytest.fixture
def registry(bridge_devices: list[dict[str, Any]]) -> Registry:
    registry = Registry(commander=None, rooms=None)
    registry.apply_devices(bridge_devices, AT)
    return registry


def _exposes(*raw: dict[str, Any]) -> list[Expose]:
    return parse_exposes(raw)


def test_values_are_none_until_reported(registry: Registry) -> None:
    klima = registry.device("arbeitszimmer/klima")

    assert klima.temperature.value is None
    assert klima.temperature.updated_at is None
    assert klima.battery.value is None


def test_reads_typed_values(registry: Registry) -> None:
    registry.apply_state(
        "arbeitszimmer/klima",
        {"temperature": 21, "battery": 87.0, "linkquality": 120},
        AT,
    )
    klima = registry.device("arbeitszimmer/klima")

    assert klima.temperature.value == 21.0
    assert isinstance(klima.temperature.value, float)
    assert klima.battery.value == 87
    assert isinstance(klima.battery.value, int)
    assert klima.link_quality.value == 120


def test_ignores_values_of_the_wrong_type(registry: Registry) -> None:
    registry.apply_state(
        "arbeitszimmer/klima", {"temperature": "warm", "battery": True}, AT
    )
    klima = registry.device("arbeitszimmer/klima")

    assert klima.temperature.value is None
    assert klima.battery.value is None


def test_occupancy_is_a_boolean_and_illuminance_a_float(registry: Registry) -> None:
    registry.apply_state(
        "arbeitszimmer/bewegung", {"occupancy": True, "illuminance": 31}, AT
    )

    assert registry.device("arbeitszimmer/bewegung").occupancy.value is True
    assert registry.device("arbeitszimmer/bewegung").illuminance.value == 31.0


def test_contact_is_true_when_closed_although_value_on_is_false(
    registry: Registry,
) -> None:
    registry.apply_state("flur/tuer", {"contact": True}, AT)
    contact = registry.device("flur/tuer").contact

    assert contact.value_on is False
    assert contact.value is True


def test_switch_and_power_meter_values(registry: Registry) -> None:
    name = "arbeitszimmer/schreibtisch-steckdose"
    registry.apply_state(
        name,
        {"state": "ON", "power": 12.5, "energy": 3.25, "voltage": 231, "current": 0.05},
        AT,
    )
    plug = registry.device(name)

    assert plug.switch.is_on is True
    assert plug.power_meter.value == PowerReading(
        power=12.5, energy=3.25, voltage=231.0, current=0.05
    )


def test_light_values_in_friendly_units(registry: Registry) -> None:
    registry.apply_state(
        "wohnzimmer/stehlampe",
        {
            "state": "OFF",
            "brightness": 254,
            "color_temp": 500,
            "color": {"x": 0.3, "y": 0.3},
        },
        AT,
    )
    lamp = registry.device("wohnzimmer/stehlampe").light

    assert lamp.is_on is False
    assert lamp.brightness == 1.0
    assert lamp.color_temp == 2000
    assert lamp.value.color == {"x": 0.3, "y": 0.3}


def test_prefers_illuminance_lux_on_older_zigbee2mqtt() -> None:
    capabilities, raw = build_capabilities(
        _exposes(
            {
                "type": "numeric",
                "name": "illuminance",
                "property": "illuminance",
                "access": 1,
            },
            {
                "type": "numeric",
                "name": "illuminance_lux",
                "property": "illuminance_lux",
                "access": 1,
                "unit": "lx",
            },
        )
    )

    assert [(type(c), c.keys) for c in capabilities] == [
        (Illuminance, ("illuminance_lux",))
    ]
    assert [r.key for r in raw] == ["illuminance"]


def test_light_without_brightness_or_color_temp() -> None:
    capabilities, _ = build_capabilities(
        _exposes(
            {
                "type": "light",
                "features": [
                    {
                        "type": "binary",
                        "name": "state",
                        "property": "state",
                        "access": 7,
                        "value_on": "ON",
                        "value_off": "OFF",
                    }
                ],
            },
        )
    )
    light = capabilities[0]

    assert isinstance(light, Light)
    assert (light.brightness_range, light.color_temp_range, light.kelvin_range) == (
        None,
        None,
        None,
    )
    assert light.brightness is None


def test_raw_fallback_and_existing_climate_properties_are_preserved() -> None:
    capabilities, raw = build_capabilities(
        _exposes(
            {
                "type": "light",
                "features": [
                    {"type": "numeric", "name": "brightness", "property": "brightness"}
                ],
            },
            {
                "type": "climate",
                "features": [
                    {
                        "type": "numeric",
                        "name": "local_temperature",
                        "property": "local_temperature",
                        "access": 5,
                    },
                    {
                        "type": "enum",
                        "name": "system_mode",
                        "property": "system_mode",
                        "access": 7,
                        "values": ["off", "heat"],
                    },
                ],
            },
            {"type": "list", "name": "schedule", "property": "schedule", "access": 3},
        )
    )

    assert [type(c) for c in capabilities] == [Climate]
    assert all(isinstance(r, RawFeature) for r in raw)
    assert [r.name for r in raw] == [
        "brightness",
        "local_temperature",
        "system_mode",
        "schedule",
    ]
