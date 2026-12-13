import json
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import AT
from z2mify import (
    AnyEvent,
    AvailabilityChanged,
    BridgeStateChanged,
    Decoder,
    DeviceAdded,
    MessageSkipped,
    Occupancy,
    StateReported,
    Switch,
    Temperature,
    ValueChanged,
    Z2MError,
)
from z2mify.testing import numeric

KLIMA = "arbeitszimmer/klima"
MOTION = "arbeitszimmer/bewegung"
PLUG = "arbeitszimmer/schreibtisch-steckdose"
WALL = "kueche/wandschalter"


def _encode(payload: object) -> bytes:
    return json.dumps(payload).encode()


@pytest.fixture
def recording(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> list[tuple[str, bytes]]:
    return [
        ("zigbee2mqtt/bridge/devices", _encode(bridge_devices)),
        ("zigbee2mqtt/bridge/groups", _encode(bridge_groups)),
        (f"zigbee2mqtt/{KLIMA}", b'{"temperature": 21.5}'),
        (f"zigbee2mqtt/{KLIMA}/availability", b'{"state": "online"}'),
        (f"zigbee2mqtt/{KLIMA}", b'{"temperature": 22.0, "humidity": 40}'),
    ]


def _retained(events: Iterable[AnyEvent]) -> list[tuple[str, bool]]:
    return [
        (e.device.name, e.retained)
        for e in events
        if isinstance(e, StateReported | ValueChanged | AvailabilityChanged)
    ]


def _replay(recording: list[tuple[str, bytes]]) -> list[dict[str, Any]]:
    decoder = Decoder()
    return [
        event.model_dump(mode="json")
        for offset, (topic, payload) in enumerate(recording)
        for event in decoder.feed(topic, payload, at=AT + timedelta(seconds=offset))
    ]


def test_stamps_events_and_state_with_the_given_time(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    later = AT + timedelta(hours=3)

    added = decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)
    changes = decoder.feed(f"zigbee2mqtt/{KLIMA}", b'{"temperature": 21.5}', at=later)

    assert decoder.devices_loaded
    assert {e.at for e in added} == {AT}
    assert all(isinstance(e, DeviceAdded) for e in added)
    assert [(type(e), e.at) for e in changes] == [
        (StateReported, later),
        (ValueChanged, later),
    ]
    assert decoder.device(KLIMA).temperature.updated_at == later


def test_same_messages_and_times_give_the_same_events(
    recording: list[tuple[str, bytes]],
) -> None:
    first = _replay(recording)

    assert first == _replay(recording)
    assert len(first) > len(recording)


def test_repeated_state_gives_a_report_without_changes(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)
    decoder.feed(f"zigbee2mqtt/{KLIMA}", b'{"temperature": 21.5}', at=AT)

    (report,) = decoder.feed(f"zigbee2mqtt/{KLIMA}", b'{"temperature": 21.5}', at=AT)

    assert isinstance(report, StateReported)
    assert report.changed == ()


def test_buffers_state_that_arrives_before_the_registry(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()

    early = decoder.feed(f"zigbee2mqtt/{KLIMA}", b'{"temperature": 19.0}', at=AT)
    events = decoder.feed(
        "zigbee2mqtt/bridge/devices",
        _encode(bridge_devices),
        at=AT + timedelta(seconds=1),
    )

    assert early == []
    assert [
        (e.device.name, e.new, e.at)
        for e in events
        if isinstance(e, ValueChanged) and isinstance(e.capability, Temperature)
    ] == [(KLIMA, 19.0, AT)]


def test_marks_events_from_retained_messages(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)

    replayed = decoder.feed(
        f"zigbee2mqtt/{KLIMA}", b'{"temperature": 19.0}', at=AT, retained=True
    )
    availability = decoder.feed(
        f"zigbee2mqtt/{KLIMA}/availability", b"online", at=AT, retained=True
    )
    live = decoder.feed(f"zigbee2mqtt/{KLIMA}", b'{"temperature": 20.0}', at=AT)

    assert _retained(replayed) == [(KLIMA, True), (KLIMA, True)]
    assert _retained(availability) == [(KLIMA, True)]
    assert _retained(live) == [(KLIMA, False), (KLIMA, False)]
    assert decoder.device(KLIMA).temperature.value == 20.0


def test_replays_buffered_reports_in_arrival_order(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    topic = f"zigbee2mqtt/{MOTION}"
    availability_at = AT + timedelta(seconds=1)
    live_at = AT + timedelta(seconds=2)
    decoder.feed(topic, b'{"occupancy": true}', at=AT, retained=True)
    decoder.feed(f"{topic}/availability", b"online", at=availability_at, retained=True)
    decoder.feed(topic, b'{"battery": 80}', at=live_at)

    events = decoder.feed(
        "zigbee2mqtt/bridge/devices",
        _encode(bridge_devices),
        at=live_at + timedelta(seconds=1),
    )
    reports = [e for e in events if not isinstance(e, DeviceAdded)]

    assert [(type(e), e.at) for e in reports] == [
        (StateReported, AT),
        (ValueChanged, AT),
        (AvailabilityChanged, availability_at),
        (StateReported, live_at),
        (ValueChanged, live_at),
    ]
    assert _retained(reports) == [
        (MOTION, True),
        (MOTION, True),
        (MOTION, True),
        (MOTION, False),
        (MOTION, False),
    ]
    early, occupancy, _, live, _ = reports
    assert isinstance(occupancy, ValueChanged) and isinstance(
        occupancy.capability, Occupancy
    )
    assert isinstance(early, StateReported) and early.payload == {"occupancy": True}
    assert early.device_state.available is None
    assert isinstance(live, StateReported) and live.payload == {"battery": 80}
    assert live.device_state.available is True
    assert live.device_state.raw == {"occupancy": True, "battery": 80}
    assert live.device_state.updated_at == {"occupancy": AT, "battery": live_at}


def test_reports_name_the_endpoint_of_changed_capabilities(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)

    report, *_ = decoder.feed(
        f"zigbee2mqtt/{WALL}", b'{"state_left": "ON", "state_right": "OFF"}', at=AT
    )

    assert isinstance(report, StateReported)
    assert sorted(report.changed) == ["switch_left", "switch_right"]
    assert (report.value(Switch, "left"), report.value(Switch, "right")) == (
        True,
        False,
    )


def test_reports_changes_of_the_bridge_state() -> None:
    decoder = Decoder()
    states = [b'{"state": "online"}', b'{"state": "online"}', b"offline"]

    events = [
        event
        for payload in states
        for event in decoder.feed("zigbee2mqtt/bridge/state", payload, at=AT)
    ]

    assert events == [
        BridgeStateChanged(at=AT, online=True),
        BridgeStateChanged(at=AT, online=False),
    ]
    assert decoder.bridge_online is False


def test_forgotten_bridge_state_is_reported_again() -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/state", b'{"state": "online"}', at=AT)

    decoder.forget_bridge_state()

    assert decoder.bridge_online is None
    events = decoder.feed("zigbee2mqtt/bridge/state", b'{"state": "online"}', at=AT)
    assert events == [BridgeStateChanged(at=AT, online=True)]


def test_bridge_state_is_unknown_until_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    decoder = Decoder()

    (skipped,) = decoder.feed("zigbee2mqtt/bridge/state", b'{"state": "x"}', at=AT)

    assert isinstance(skipped, MessageSkipped)
    assert decoder.bridge_online is None
    assert "Unknown bridge state" in caplog.text


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("other/arbeitszimmer/klima", b'{"temperature": 1}'),
        (f"zigbee2mqtt/{KLIMA}", b""),
        (f"zigbee2mqtt/{PLUG}/set", b'{"state": "ON"}'),
        (f"zigbee2mqtt/{PLUG}/get", b'{"state": ""}'),
        ("zigbee2mqtt/bridge/info", b'{"version": "2.0.0"}'),
    ],
)
def test_ignores_foreign_topics_cleared_messages_and_commands(
    bridge_devices: list[dict[str, Any]], topic: str, payload: bytes
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)

    assert decoder.feed(topic, payload, at=AT) == []
    assert decoder.device(KLIMA).state.raw == {}


def test_logs_and_skips_malformed_payloads(
    bridge_devices: list[dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)

    state, availability = f"zigbee2mqtt/{KLIMA}", f"zigbee2mqtt/{KLIMA}/availability"

    events = [
        *decoder.feed(state, b"{not json", at=AT),
        *decoder.feed(state, b"[21.5]", at=AT, retained=True),
        *decoder.feed(availability, b"maybe", at=AT),
    ]

    skipped = [e for e in events if isinstance(e, MessageSkipped)]
    assert [(e.topic, e.retained) for e in skipped] == [
        (state, False),
        (state, True),
        (availability, False),
    ]
    assert skipped[1].error == "Expected a JSON object, got list"
    assert events == skipped
    assert caplog.text.count("Skipping malformed payload") == 3


def test_reports_what_is_left_out_of_the_registry() -> None:
    decoder = Decoder()
    sensor = {
        "ieee_address": "0x0000000000000001",
        "friendly_name": "sensor",
        "definition": {
            "exposes": [numeric("temperature"), {**numeric("x"), "presets": None}]
        },
    }
    devices = "zigbee2mqtt/bridge/devices"

    events = [
        *decoder.feed(devices, _encode([sensor, {"friendly_name": "y"}]), at=AT),
        *decoder.feed("zigbee2mqtt/bridge/groups", _encode([None]), at=AT),
    ]
    repeated = decoder.feed(devices, _encode([sensor]), at=AT)

    assert [(e.topic, e.error) for e in events if isinstance(e, MessageSkipped)] == [
        (
            devices,
            "Malformed expose of 'sensor': "
            "numeric.presets: Input should be a valid tuple",
        ),
        (devices, "Malformed device entry: ieee_address: Field required"),
        (
            "zigbee2mqtt/bridge/groups",
            "Malformed group entry: Input should be a valid dictionary or "
            "instance of _BridgeGroup",
        ),
    ]
    assert [type(e) for e in events if not isinstance(e, MessageSkipped)] == [
        DeviceAdded
    ]
    assert repeated == []


def test_uses_a_custom_base_topic(bridge_devices: list[dict[str, Any]]) -> None:
    decoder = Decoder(base_topic="z2m/")

    decoder.feed("z2m/bridge/devices", _encode(bridge_devices), at=AT)

    assert KLIMA in decoder.devices.names


async def test_devices_cannot_send_commands_without_a_client(
    bridge_devices: list[dict[str, Any]],
) -> None:
    decoder = Decoder()
    decoder.feed("zigbee2mqtt/bridge/devices", _encode(bridge_devices), at=AT)

    with pytest.raises(Z2MError, match="not attached"):
        await decoder.device(PLUG).switch.on()
