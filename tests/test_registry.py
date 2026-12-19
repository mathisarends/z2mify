from collections.abc import Container
from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import AT
from z2mify import (
    Access,
    AvailabilityChanged,
    Battery,
    CapabilityNotSupported,
    CapabilityType,
    ColorMode,
    Contact,
    Device,
    DeviceAdded,
    DeviceNotFound,
    DeviceRemoved,
    DeviceRenamed,
    DeviceType,
    DeviceUpdated,
    ExposeType,
    Humidity,
    Illuminance,
    LinkQuality,
    Occupancy,
    PowerMeter,
    Presence,
    Pressure,
    RawFeature,
    Switch,
    Temperature,
    ValueChanged,
)
from z2mify.registry import Registry
from z2mify.testing import numeric, switch

KLIMA = "arbeitszimmer/klima"


@pytest.fixture
def registry(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> Registry:
    registry = Registry(commander=None, rooms=None)
    registry.apply_devices(bridge_devices, AT)
    registry.apply_groups(bridge_groups)
    return registry


def test_models_devices_by_capability(registry: Registry) -> None:
    klima = registry.device(KLIMA)

    assert [type(c) for c in klima.capabilities] == [
        Battery,
        Temperature,
        Humidity,
        Pressure,
        LinkQuality,
    ]
    assert klima.temperature.unit == "°C"
    assert klima.battery.value_max == 100


def test_battery_voltage_is_not_a_power_meter(registry: Registry) -> None:
    klima = registry.device(KLIMA)

    assert [r.name for r in klima.raw_features] == ["voltage"]
    assert not klima.has(PowerMeter)


def test_keeps_registry_metadata(registry: Registry) -> None:
    klima = registry.device(KLIMA)

    assert klima.ieee == "0x00158d0000000002"
    assert (klima.model, klima.vendor, klima.power_source, klima.type) == (
        "WSDCGQ11LM",
        "Aqara",
        "Battery",
        "EndDevice",
    )
    assert klima.room == "arbeitszimmer"
    assert klima.type is DeviceType.END_DEVICE


def test_unknown_device_types_still_load(bridge_devices: list[dict[str, Any]]) -> None:
    bridge_devices[1]["type"] = "SomethingNew"
    registry = Registry(commander=None, rooms=None)
    registry.apply_devices(bridge_devices, AT)

    device = registry.device(bridge_devices[1]["friendly_name"])

    assert device.type is DeviceType.UNKNOWN
    assert not device.is_coordinator


def test_ieee_addresses_match_in_any_case(bridge_devices: list[dict[str, Any]]) -> None:
    registry = Registry(commander=None, rooms={"0x00158D0000000005": "eingang"})
    registry.apply_devices(bridge_devices, AT)

    assert registry.device("flur/tuer").room == "eingang"
    known: Container[object] = registry.devices
    assert "0x00158D0000000002" in known
    assert "0x00158d0000000002" in known
    assert "0x00158d00000000ff" not in known
    assert Device(name="x", ieee="0x00158D00000000AB", type="Router").ieee == (
        "0x00158d00000000ab"
    )


def test_typed_capabilities_win_over_raw_features_of_the_same_name() -> None:
    registry = Registry(commander=None, rooms=None)
    registry.apply_devices(
        [
            {
                "ieee_address": "0x0000000000000001",
                "friendly_name": "flur/licht",
                "type": "EndDevice",
                "definition": {
                    "exposes": [
                        numeric("illuminance"),
                        numeric("illuminance_lux", unit="lx"),
                    ]
                },
            }
        ],
        AT,
    )
    registry.apply_state(
        "flur/licht", {"illuminance": 30000, "illuminance_lux": 120}, AT
    )

    device = registry.device("flur/licht")

    assert [r.name for r in device.raw_features] == ["illuminance"]
    assert device.illuminance.value == 120
    assert device.state.values == {"illuminance": 120}
    assert device.state.raw["illuminance"] == 30000


def test_looks_devices_up_by_name_or_ieee(registry: Registry) -> None:
    assert registry.device(ieee="0x00158D0000000002").name == KLIMA
    with pytest.raises(DeviceNotFound):
        registry.device("nope")
    with pytest.raises(DeviceNotFound):
        registry.device(ieee="0x0")
    with pytest.raises(TypeError):
        registry.device()


def test_marks_coordinator_and_unsupported_devices(registry: Registry) -> None:
    devices = registry.devices
    unusable = sorted(d.name for d in devices if not d.usable)

    assert unusable == ["0x000d6f000000000a", "Coordinator", "bad/klima"]
    assert registry.device("Coordinator").is_coordinator
    assert devices.with_capability(Temperature).names == [KLIMA]
    assert devices.with_capability(Temperature, include_unusable=True).names == [
        "0x000d6f000000000a",
        KLIMA,
    ]


def test_maps_occupancy_illuminance_and_contact(registry: Registry) -> None:
    motion = registry.device("arbeitszimmer/bewegung")
    door = registry.device("flur/tuer")

    assert motion.has(Occupancy) and motion.has(Illuminance)
    assert door.has(Contact)


def test_maps_radar_presence_apart_from_motion(registry: Registry) -> None:
    radar = registry.device("wohnzimmer/praesenz")
    motion = registry.device("arbeitszimmer/bewegung")

    assert radar.has(Presence) and radar.has(Illuminance)
    assert not radar.has(Occupancy)
    assert radar.presence.name == "presence"
    assert not motion.has(Presence)

    registry.apply_state("wohnzimmer/praesenz", {"presence": True}, AT)
    assert radar.presence.value is True


def test_preserves_unknown_exposes_as_raw_features(registry: Registry) -> None:
    presence = registry.device("wohnzimmer/praesenz")

    assert {r.name for r in presence.raw_features} == {
        "target_distance",
        "fading_time",
        "motion_state",
    }
    fading = next(r for r in presence.raw_features if r.name == "fading_time")
    assert (fading.expose_type, fading.unit, fading.access) == ("numeric", "s", 3)
    assert fading.expose_type is ExposeType.NUMERIC
    assert fading.access is Access.PUBLISHED | Access.SETTABLE
    restored = RawFeature.model_validate_json(fading.model_dump_json())
    assert restored.expose_type is ExposeType.NUMERIC
    assert restored.access is fading.access


def test_maps_plugs_to_switch_and_power_meter(registry: Registry) -> None:
    plug = registry.device("arbeitszimmer/schreibtisch-steckdose")

    assert plug.switch.key == "state"
    assert plug.switch.value_toggle == "TOGGLE"
    meter = plug.power_meter
    assert (
        meter.power_key,
        meter.energy_key,
        meter.voltage_key,
        meter.current_key,
    ) == ("power", "energy", "voltage", "current")


def test_addresses_multi_endpoint_switches_by_endpoint(registry: Registry) -> None:
    wall = registry.device("kueche/wandschalter")

    assert set(wall.switches) == {"left", "right"}
    assert wall.switches["right"].key == "state_right"
    assert wall.get(Switch, "left").name == "switch_left"
    with pytest.raises(CapabilityNotSupported, match="endpoints"):
        _ = wall.switch


def test_finds_devices_with_a_capability_on_multiple_endpoints(
    registry: Registry,
) -> None:
    assert registry.devices.with_capability(Switch).names == [
        "arbeitszimmer/schreibtisch-steckdose",
        "kueche/wandschalter",
    ]


def test_maps_lights_with_ranges_in_device_units(registry: Registry) -> None:
    lamp = registry.device("wohnzimmer/stehlampe").light

    assert lamp.brightness_range == (0, 254)
    assert lamp.color_temp_range == (150, 500)
    assert lamp.kelvin_range == (2000, 6667)
    assert lamp.color_key == "color"
    assert lamp.color_modes == (ColorMode.XY, ColorMode.HS)
    assert all(isinstance(mode, ColorMode) for mode in lamp.color_modes)


def test_absent_capabilities_raise(registry: Registry) -> None:
    with pytest.raises(CapabilityNotSupported, match="Light"):
        _ = registry.device(KLIMA).light


def test_groups_share_controls_all_members_support(registry: Registry) -> None:
    group = registry.group("wohnzimmer")

    assert group.member_ieees == {"0x0017880100000008", "0x0017880100000009"}
    light = group.light
    assert light.color_temp_range == (153, 454)
    assert light.color_key is None
    assert not group.has(Switch)
    assert registry.group("leer").capabilities == ()
    assert registry.devices.in_group(group).names == [
        "wohnzimmer/leselampe",
        "wohnzimmer/stehlampe",
    ]
    with pytest.raises(DeviceNotFound):
        registry.group("arbeitszimmer/klima")


@pytest.mark.parametrize("endpoint", [2, "2", "right"])
def test_group_controls_use_the_member_endpoint(endpoint: int | str) -> None:
    registry = Registry(commander=None, rooms=None)
    ieee = "0x0000000000000001"
    left = switch(endpoint="left", access=1)
    registry.apply_devices(
        [
            {
                "ieee_address": ieee,
                "friendly_name": "wall",
                "endpoints": {"1": {"name": "left"}, "2": {"name": "right"}},
                "definition": {"exposes": [left, switch(endpoint="right")]},
            }
        ],
        AT,
    )
    registry.apply_groups(
        [
            {
                "id": 1,
                "friendly_name": "left_group",
                "members": [{"ieee_address": ieee, "endpoint": 1}],
            },
            {
                "id": 2,
                "friendly_name": "right_group",
                "members": [{"ieee_address": ieee, "endpoint": endpoint}],
            },
        ]
    )

    assert registry.group("right_group").switch.key == "state"
    assert registry.group("left_group").capabilities == ()


def test_lists_rooms_and_filters_by_room(registry: Registry) -> None:
    assert registry.rooms() == ["arbeitszimmer", "bad", "flur", "kueche", "wohnzimmer"]
    assert registry.devices.in_room("flur").names == ["flur/tuer"]


def test_merges_partial_state_reports(registry: Registry) -> None:
    registry.apply_state(KLIMA, {"temperature": 21.5, "humidity": 40}, AT)
    registry.apply_state(KLIMA, {"humidity": 41.2}, AT + timedelta(seconds=5))
    klima = registry.device(KLIMA)

    assert klima.temperature.value == 21.5
    assert klima.humidity.value == 41.2
    assert klima.humidity.updated_at == AT + timedelta(seconds=5)
    assert klima.pressure.value is None
    assert klima.state.raw == {"temperature": 21.5, "humidity": 41.2}
    assert klima.state.values["temperature"] == 21.5
    assert klima.last_seen == AT + timedelta(seconds=5)


def test_prefers_zigbee2mqtt_last_seen(registry: Registry) -> None:
    registry.apply_state(
        KLIMA, {"temperature": 20, "last_seen": "2026-12-08T08:59:00+01:00"}, AT
    )

    assert registry.device(KLIMA).last_seen == AT - timedelta(hours=1, minutes=1)


def test_emits_value_changes_for_changed_capabilities(registry: Registry) -> None:
    first = registry.apply_state(KLIMA, {"temperature": 21.5, "linkquality": 80}, AT)
    second = registry.apply_state(KLIMA, {"temperature": 21.5, "linkquality": 90}, AT)

    assert [
        (type(e.capability), e.old, e.new) for e in first if isinstance(e, ValueChanged)
    ] == [(Temperature, None, 21.5), (LinkQuality, None, 80)]
    assert [
        (type(e.capability), e.old, e.new)
        for e in second
        if isinstance(e, ValueChanged)
    ] == [(LinkQuality, 80, 90)]


def test_buffers_state_until_the_device_is_known(
    bridge_devices: list[dict[str, Any]],
) -> None:
    registry = Registry(commander=None, rooms=None)
    registry.apply_state(KLIMA, {"temperature": 19.0}, AT)
    registry.apply_state(KLIMA, {"humidity": 50}, AT)
    registry.apply_availability(KLIMA, {"state": "online"}, AT)

    events = registry.apply_devices(bridge_devices, AT)
    klima = registry.device(KLIMA)

    assert (klima.temperature.value, klima.humidity.value, klima.available) == (
        19.0,
        50,
        True,
    )
    assert any(isinstance(e, AvailabilityChanged) for e in events)


def test_tracks_availability(registry: Registry) -> None:
    assert registry.device(KLIMA).available is None

    online = registry.apply_availability(KLIMA, {"state": "online"}, AT)
    again = registry.apply_availability(KLIMA, "online", AT)
    offline = registry.apply_availability(KLIMA, "offline", AT)

    assert [e.available for e in online if isinstance(e, AvailabilityChanged)] == [True]
    assert again == []
    assert registry.device(KLIMA).available is False
    assert len(offline) == 1
    with pytest.raises(ValueError):
        registry.apply_availability(KLIMA, {"state": "maybe"}, AT)


def test_diffs_device_lists(bridge_devices: list[dict[str, Any]]) -> None:
    registry = Registry(commander=None, rooms=None)
    added = registry.apply_devices(bridge_devices, AT)
    registry.apply_state(KLIMA, {"temperature": 22.0}, AT)
    kept = registry.device("flur/tuer")

    renamed = [dict(d) for d in bridge_devices if d["friendly_name"] != "flur/tuer"]
    for entry in renamed:
        if entry["friendly_name"] == KLIMA:
            entry["friendly_name"] = "buero/klima"
    changes = registry.apply_devices(renamed, AT)

    assert len([e for e in added if isinstance(e, DeviceAdded)]) == len(bridge_devices)
    assert [
        (type(e), e.device.name)
        for e in changes
        if isinstance(e, DeviceRenamed | DeviceRemoved)
    ] == [
        (DeviceRenamed, "buero/klima"),
        (DeviceRemoved, "flur/tuer"),
    ]
    match changes[0]:
        case DeviceRenamed(device, old_name):
            assert (device.name, old_name) == ("buero/klima", KLIMA)
        case other:
            pytest.fail(f"expected a rename, got {other!r}")
    moved = registry.device("buero/klima")
    assert moved.temperature.value == 22.0
    assert moved.room == "buero"
    assert registry.device("arbeitszimmer/bewegung") is registry.device(
        "arbeitszimmer/bewegung"
    )
    assert kept.name == "flur/tuer"


def test_reports_updated_devices_once_their_entry_changes(
    bridge_devices: list[dict[str, Any]],
) -> None:
    registry = Registry(commander=None, rooms=None)
    (entry,) = [d for d in bridge_devices if d["friendly_name"] == KLIMA]
    others = [d for d in bridge_devices if d is not entry]
    joined = {**entry, "interview_completed": False, "definition": None}
    registry.apply_devices([*others, joined], AT)
    before = registry.device(ieee=entry["ieee_address"])

    updated = registry.apply_devices(bridge_devices, AT)
    rebound = {**entry, "network_address": 4711}
    unchanged = registry.apply_devices([*others, rebound], AT)
    moved = registry.apply_devices([*others, {**entry, "friendly_name": "a/b"}], AT)
    both = registry.apply_devices(
        [*others, {**entry, "friendly_name": "c/d", "disabled": True}], AT
    )

    (event,) = updated
    assert isinstance(event, DeviceUpdated)
    assert before.capabilities == ()
    assert event.device.capabilities != ()
    assert event.device.usable
    assert unchanged == []
    assert [type(e) for e in moved] == [DeviceRenamed]
    assert [type(e) for e in both] == [DeviceRenamed, DeviceUpdated]


def test_keeps_devices_with_malformed_exposes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = Registry(commander=None, rooms=None)
    definition = {"exposes": [numeric("temperature"), {**numeric("x"), "access": "r"}]}
    entry = {
        "ieee_address": "0x0000000000000001",
        "friendly_name": "sensor",
        "definition": definition,
    }

    (added,) = registry.apply_devices([entry], AT)

    assert isinstance(added, DeviceAdded)
    assert added.device.has(Temperature)
    assert not added.device.has_feature("x")
    assert "Skipping malformed expose of 'sensor'" in caplog.text


def test_keeps_known_devices_while_their_entry_is_malformed(
    bridge_devices: list[dict[str, Any]], registry: Registry
) -> None:
    broken = [
        {**d, "supported": "perhaps"} if d["friendly_name"] == KLIMA else d
        for d in bridge_devices
    ]
    klima = registry.device(KLIMA)

    assert registry.apply_devices(broken, AT) == []
    assert registry.device(KLIMA) is klima
    assert registry.apply_devices(bridge_devices, AT) == []
    assert registry.device(KLIMA) is klima
    assert registry.device(KLIMA).has(Temperature)


def test_skips_malformed_entries(bridge_devices: list[dict[str, Any]]) -> None:
    registry = Registry(commander=None, rooms=None)
    registry.apply_devices([{"friendly_name": "no ieee"}, *bridge_devices], AT)

    assert len(registry.devices) == len(bridge_devices)
    with pytest.raises(ValueError):
        registry.apply_devices({"not": "a list"}, AT)
    with pytest.raises(ValueError):
        registry.apply_state(KLIMA, [1, 2], AT)


def test_rooms_can_be_mapped_or_resolved(bridge_devices: list[dict[str, Any]]) -> None:
    mapped = Registry(
        commander=None, rooms={"0x00158d0000000005": "eingang", KLIMA: "buero"}
    )
    mapped.apply_devices(bridge_devices, AT)
    resolved = Registry(commander=None, rooms=lambda d: "haus" if d.usable else None)
    resolved.apply_devices(bridge_devices, AT)

    assert mapped.device("flur/tuer").room == "eingang"
    assert mapped.device(KLIMA).room == "buero"
    assert mapped.device("wohnzimmer/praesenz").room == "wohnzimmer"
    assert resolved.rooms() == ["haus"]
    assert resolved.device("Coordinator").room is None


def test_devices_dump_to_json(registry: Registry) -> None:
    registry.apply_state(
        "wohnzimmer/stehlampe",
        {"state": "ON", "brightness": 127, "color_temp": 370},
        AT,
    )
    dumped = registry.device("wohnzimmer/stehlampe").model_dump(mode="json")

    light = next(c for c in dumped["capabilities"] if "state_key" in c)
    assert light["value"] == {
        "is_on": True,
        "brightness": 0.5,
        "color_temp": 2703,
        "color": None,
    }
    assert dumped["available"] is None
    assert any(r["feature"] == "effect" for r in dumped["raw_features"])
    assert isinstance(registry.device(KLIMA).raw_features[0], RawFeature)
    assert registry.device(KLIMA).temperature.type is CapabilityType.TEMPERATURE
