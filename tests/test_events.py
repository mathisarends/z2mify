import asyncio
import logging
from datetime import timedelta
from typing import Any, Literal, assert_never, assert_type

import pytest
from pydantic import JsonValue, TypeAdapter

from tests.conftest import AT
from z2mify import (
    Action,
    AnyEvent,
    AvailabilityChanged,
    Battery,
    BridgeStateChanged,
    ConnectionLost,
    ConnectionRestored,
    Contact,
    Decoder,
    DeviceAdded,
    DeviceRemoved,
    DeviceRenamed,
    DeviceUpdated,
    Event,
    Illuminance,
    Light,
    LightState,
    MessageSkipped,
    Occupancy,
    PowerMeter,
    PowerReading,
    Resynced,
    StateReported,
    Temperature,
    ValueChanged,
)
from z2mify.testing import FakeZ2M, binary, numeric

KLIMA = "arbeitszimmer/klima"
MOTION = "arbeitszimmer/bewegung"
DOOR = "flur/tuer"
LAMP = "wohnzimmer/stehlampe"


@pytest.fixture
def fake(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> FakeZ2M:
    return FakeZ2M(devices=bridge_devices, groups=bridge_groups)


async def _drain(stream: Any) -> list[AnyEvent]:
    events: list[AnyEvent] = []
    while True:
        try:
            async with asyncio.timeout(0.05):
                events.append(await anext(stream))
        except TimeoutError:
            return events


async def test_streams_value_changes_filtered_by_capability_and_room(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(Occupancy, room="arbeitszimmer")
        await fake.report(MOTION, {"occupancy": True, "illuminance": 10})
        await fake.report(DOOR, {"contact": False})
        await fake.report(MOTION, {"occupancy": False})

        events = await _drain(stream)

    assert [
        (type(e), e.device.name, e.old, e.new)
        for e in events
        if isinstance(e, ValueChanged)
    ] == [
        (ValueChanged, MOTION, None, True),
        (ValueChanged, MOTION, True, False),
    ]
    assert all(
        isinstance(e.capability, Occupancy)
        for e in events
        if isinstance(e, ValueChanged)
    )
    assert len(events) == 2


async def test_repeated_readings_are_reports_but_no_changes(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        changes = z2m.events(Occupancy)
        reports = z2m.events(StateReported, device=MOTION)
        for _ in range(3):
            await fake.report(MOTION, {"occupancy": True})

        assert len(await _drain(changes)) == 1
        assert len(await _drain(reports)) == 3


async def test_reports_each_message_whole_before_its_value_changes(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(device=MOTION)
        await fake.report(MOTION, {"occupancy": True, "illuminance": 40})
        await fake.report(MOTION, {"occupancy": True})

        events = await _drain(stream)

    first, *changes, repeat = events
    assert isinstance(first, StateReported)
    assert first.payload == {"occupancy": True, "illuminance": 40}
    assert set(first.changed) == {"occupancy", "illuminance"}
    assert (first.value(Occupancy), first.value(Illuminance)) == (True, 40.0)
    assert [type(e) for e in changes] == [ValueChanged, ValueChanged]
    assert isinstance(repeat, StateReported)
    assert repeat.changed == ()
    assert repeat.value(Illuminance) == 40.0


async def test_readings_distinguish_partial_and_repeated_reports(fake: FakeZ2M) -> None:
    decoder = Decoder()
    (registry,) = fake.retained("zigbee2mqtt/bridge/devices")
    decoder.feed(registry.topic, registry.payload, at=AT)
    topic = f"zigbee2mqtt/{MOTION}"
    decoded = []
    async with fake.client() as z2m:
        stream = z2m.events(StateReported, device=MOTION)
        for payload in (
            b'{"occupancy":true}',
            b'{"illuminance":70}',
            b'{"occupancy":true}',
            b'{"occupancy":false}',
        ):
            fake.publish(topic, payload)
            report, *_ = decoder.feed(topic, payload, at=AT)
            assert isinstance(report, StateReported)
            decoded.append(report)
        await fake.settle()

    queued = [r async for r in stream if isinstance(r, StateReported)]
    assert (
        _readings(queued)
        == _readings(decoded)
        == [
            (True, True, True, ("occupancy",)),
            (None, False, True, ("illuminance",)),
            (True, True, True, ()),
            (False, True, False, ("occupancy",)),
        ]
    )
    assert queued[1].reading(Illuminance) == 70.0
    assert queued[2].reading(Illuminance) is None
    assert queued[2].value(Illuminance) == 70.0
    assert queued[0].device.occupancy.value is False


def _readings(
    reports: list[StateReported],
) -> list[tuple[bool | None, bool, bool | None, tuple[str, ...]]]:
    return [
        (r.reading(Occupancy), r.contains(Occupancy), r.value(Occupancy), r.changed)
        for r in reports
    ]


async def test_readings_use_the_exposed_keys_endpoints_and_values() -> None:
    fake = FakeZ2M()
    motion = binary("occupancy", value_on="ON", value_off="OFF")
    fake.add_device(
        MOTION,
        exposes=[
            {**motion, "property": "near", "endpoint": "left"},
            {**motion, "property": "far", "endpoint": "right"},
            {**numeric("illuminance", endpoint="left"), "property": "lux"},
            numeric("battery"),
        ],
    )
    async with fake.client() as z2m:
        stream = z2m.events(StateReported)
        await fake.report(
            MOTION, {"near": "ON", "far": "OFF", "lux": 0, "battery": 42.2}
        )
    (report,) = [e async for e in stream if isinstance(e, StateReported)]
    restored = StateReported.model_validate_json(report.model_dump_json())
    assert not restored.contains(Occupancy)
    assert restored.reading(Occupancy) is None
    assert restored.contains(Occupancy, "left")
    assert restored.reading(Occupancy, "left") is True
    assert restored.reading(Occupancy, "right") is False
    assert restored.reading(Illuminance, "left") == 0.0
    assert restored.reading(Illuminance, "right") is None
    battery = restored.reading(Battery)
    assert_type(battery, int | None)
    assert battery == 42


async def test_a_handler_cannot_change_the_report_of_the_next_handler(
    fake: FakeZ2M,
) -> None:
    refused: list[str] = []
    received: list[AnyEvent] = []

    def tamper(event: Any) -> None:
        state = event.device_state
        for shared in (event.payload, state.raw, state.values, state.updated_at):
            try:
                shared["battery"] = 0
            except TypeError as error:
                refused.append(str(error))

    async with fake.client() as z2m:
        z2m.on(StateReported, tamper, device=MOTION)
        z2m.on(StateReported, received.append, device=MOTION)
        await fake.report(MOTION, {"battery": 42})
    (report,) = received
    assert isinstance(report, StateReported)
    assert len(refused) == 4
    assert report.payload == {"battery": 42}
    assert report.reading(Battery) == 42


async def test_a_handler_cannot_change_the_light_color_of_the_next_handler(
    fake: FakeZ2M,
) -> None:
    refused: list[str] = []
    received: list[AnyEvent] = []

    def tamper(event: Any) -> None:
        try:
            event.new.color["x"] = 0.9
        except TypeError as error:
            refused.append(str(error))

    async with fake.client() as z2m:
        z2m.on(ValueChanged, tamper, device=LAMP)
        z2m.on(ValueChanged, received.append, device=LAMP)
        await fake.report(LAMP, {"color": {"x": 0.3, "y": 0.4}})
    (change,) = received
    assert isinstance(change, ValueChanged)
    assert isinstance(change.new, LightState)
    assert len(refused) == 1
    assert change.new.color == {"x": 0.3, "y": 0.4}


def test_read_only_payload_is_a_copy_that_serializes_and_matches_like_a_dict(
    fake: FakeZ2M,
) -> None:
    decoder = Decoder()
    (registry,) = fake.retained("zigbee2mqtt/bridge/devices")
    decoder.feed(registry.topic, registry.payload, at=AT)
    payload: dict[str, JsonValue] = {"contact": True, "color": {"x": 0.1}}
    report = StateReported(at=AT, device=decoder.device(DOOR), payload=payload)
    payload["contact"] = False
    match report:
        case StateReported(_, {"contact": contact}):
            assert contact is True
        case _:
            pytest.fail("the payload no longer matches a mapping pattern")
    expected = {"contact": True, "color": {"x": 0.1}}
    assert type(report.model_dump()["payload"]) is dict
    assert report.model_dump(mode="json")["payload"] == expected
    restored = StateReported.model_validate_json(report.model_dump_json())
    assert restored.payload == expected
    assert restored.model_dump(mode="json") == report.model_dump(mode="json")


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_read_only_payload_keeps_the_json_schema_of_an_object(
    mode: Literal["validation", "serialization"],
) -> None:
    schema = StateReported.model_json_schema(mode=mode)
    assert schema["properties"]["payload"] == {
        "additionalProperties": {"$ref": "#/$defs/JsonValue"},
        "title": "Payload",
        "type": "object",
    }


async def test_reading_decodes_the_payload_independently_of_device_state(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        await fake.report(DOOR, {"contact": False})
        report = StateReported(
            at=AT, device=z2m.device(DOOR), payload={"contact": True}
        )

    assert report.reading(Contact) is True
    assert report.value(Contact) is False


async def test_partial_reports_keep_the_original_value_time() -> None:
    broker = FakeZ2M(cache_state=False)
    broker.add_device(MOTION, exposes=[binary("occupancy"), numeric("illuminance")])
    later = AT + timedelta(seconds=10)
    async with broker.client(clock=lambda: later) as client:
        stream = client.events(StateReported)
        await broker.report(MOTION, {"occupancy": True, "last_seen": AT.isoformat()})
        await broker.report(MOTION, {"illuminance": 42})
        async with asyncio.timeout(1):
            await anext(stream)
            report = await anext(stream)
        assert isinstance(report, StateReported)
        assert report.reading(Occupancy) is None
        assert report.value(Occupancy) is True
        assert report.value_updated_at(Occupancy) == AT
        assert report.value_updated_at(Illuminance) == later
        assert report.value_updated_at(Battery) is None
        restored = StateReported.model_validate_json(report.model_dump_json())
        assert restored.device.get(Occupancy).updated_at == AT
        assert restored.device.get(Illuminance).updated_at == later
        assert restored.device.state == report.device_state


@pytest.mark.parametrize(
    ("on", "off", "raw", "expected"),
    [
        (True, False, 1, None),
        (True, False, 0, None),
        (1, 0, True, None),
        (1, 0, 1, True),
    ],
)
async def test_binary_readings_respect_declared_json_values(
    *, on: bool | int, off: bool | int, raw: bool | int, expected: bool | None
) -> None:
    broker = FakeZ2M()
    broker.add_device(MOTION, exposes=[binary("occupancy", value_on=on, value_off=off)])
    async with broker.client() as client:
        await broker.report(MOTION, {"occupancy": raw})
        assert client.device(MOTION).occupancy.value is expected


async def test_readings_distinguish_invalid_values_from_missing_keys(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(StateReported, device=MOTION)
        await fake.report(MOTION, {"occupancy": None, "illuminance": False})
    (report,) = [e async for e in stream if isinstance(e, StateReported)]
    assert report.contains(Occupancy)
    assert report.reading(Occupancy) is None
    assert report.contains(Illuminance)
    assert report.reading(Illuminance) is None
    assert not report.contains(Battery)
    assert report.reading(Battery) is None
    assert not report.contains(Contact)
    assert report.reading(Contact) is None


async def test_reported_values_are_the_ones_of_that_message(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(StateReported, device=KLIMA)
        await fake.report(KLIMA, {"temperature": 20.0})
        await fake.report(KLIMA, {"temperature": 21.0})

        reports = [e for e in await _drain(stream) if isinstance(e, StateReported)]

    assert [r.value(Temperature) for r in reports] == [20.0, 21.0]
    assert [r.value(Contact) for r in reports] == [None, None]


async def test_rejects_value_lookups_by_non_capability_classes(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(StateReported, device=KLIMA)
        await fake.report(KLIMA, {"temperature": 20.0})
        report = (await _drain(stream))[0]

    assert isinstance(report, StateReported)
    with pytest.raises(TypeError, match="capability class"):
        report.value(LightState)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type] -- the wrong class is the input under test


async def test_filters_by_device_group_and_event_class(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        klima = z2m.device(KLIMA)
        by_device = z2m.events(device=klima)
        by_name = z2m.events(Temperature, device=KLIMA)
        by_ieee = z2m.events(Temperature, device=klima.ieee.upper())
        by_group = z2m.events(group="wohnzimmer")
        availability = z2m.events(AvailabilityChanged)
        await fake.report(KLIMA, {"temperature": 20, "humidity": 40})
        await fake.report("wohnzimmer/stehlampe", {"state": "ON"})
        await fake.set_availability(KLIMA, online=False)

        assert [type(e) for e in await _drain(by_device)] == [
            StateReported,
            ValueChanged,
            ValueChanged,
            AvailabilityChanged,
        ]
        assert [
            type(e.capability)
            for e in await _drain(by_name)
            if isinstance(e, ValueChanged)
        ] == [Temperature]
        assert [
            e.device.name for e in await _drain(by_ieee) if isinstance(e, ValueChanged)
        ] == [KLIMA]
        assert [
            e.device.name for e in await _drain(by_group) if isinstance(e, ValueChanged)
        ] == ["wohnzimmer/stehlampe"]
        assert [
            (e.device.name, e.available)
            for e in await _drain(availability)
            if isinstance(e, AvailabilityChanged)
        ] == [(KLIMA, False)]


async def test_streams_registry_changes(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(DeviceAdded, DeviceRemoved)
        fake.add_device("keller/klima", exposes=[numeric("temperature")])
        fake.remove_device(DOOR)
        await fake.settle()

        events = await _drain(stream)

    assert len(events) == 2
    assert [
        (type(e), e.device.name)
        for e in events
        if isinstance(e, DeviceAdded | DeviceRemoved)
    ] == [
        (DeviceAdded, "keller/klima"),
        (DeviceRemoved, DOOR),
    ]


async def test_streams_the_capabilities_of_a_joining_device(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(DeviceAdded, DeviceUpdated)
        fake.add_device("keller/klima", exposes=None, interview_completed=False)
        await fake.settle()
        fake.update_device(
            "keller/klima", exposes=[numeric("temperature")], interview_completed=True
        )
        await fake.report("keller/klima", {"temperature": 12})

        added, updated = await _drain(stream)

    assert isinstance(added, DeviceAdded)
    assert not added.device.has(Temperature)
    assert isinstance(updated, DeviceUpdated)
    assert updated.device.usable
    assert updated.device.temperature.value == 12
    restored = TypeAdapter(AnyEvent).validate_json(updated.model_dump_json())
    assert isinstance(restored, DeviceUpdated)
    assert restored.device.temperature.value is None


async def test_streams_skipped_messages_apart_from_device_events(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        skipped = z2m.events(MessageSkipped)
        by_device = z2m.events(device=KLIMA)
        fake.publish(f"zigbee2mqtt/{KLIMA}", b"{not json")
        await fake.settle()

        (event,) = await _drain(skipped)
        assert await _drain(by_device) == []

    assert isinstance(event, MessageSkipped)
    assert (event.topic, event.retained) == (f"zigbee2mqtt/{KLIMA}", False)
    assert "line 1" in event.error
    assert TypeAdapter(AnyEvent).validate_json(event.model_dump_json()) == event


async def test_streams_end_when_the_client_closes(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events()

    assert [e async for e in stream] == []


async def test_drops_the_oldest_events_on_overflow(
    fake: FakeZ2M, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    async with fake.client() as z2m:
        stream = z2m.events(Temperature, maxsize=2)
        for value in range(5):
            await fake.report(KLIMA, {"temperature": value})

        events = await _drain(stream)

    assert [e.new for e in events if isinstance(e, ValueChanged)] == [3.0, 4.0]
    assert stream.dropped == 3
    assert "too slow" in caplog.text


async def test_closed_streams_stop_receiving(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        async with z2m.events(Temperature) as stream:
            await fake.report(KLIMA, {"temperature": 1})
        await fake.report(KLIMA, {"temperature": 2})

        assert [
            e.new for e in [e async for e in stream] if isinstance(e, ValueChanged)
        ] == [1.0]


async def test_calls_sync_and_async_handlers(fake: FakeZ2M) -> None:
    seen: list[tuple[str, Any]] = []

    async def on_contact(event: Event) -> None:
        assert isinstance(event, ValueChanged)
        seen.append(("async", event.new))

    async with fake.client() as z2m:
        unsubscribe = z2m.on(Contact, on_contact)

        def on_door(event: Event) -> None:
            assert isinstance(event, ValueChanged)
            seen.append(("sync", event.new))

        z2m.on((Contact, Occupancy), on_door, room="flur")
        await fake.report(DOOR, {"contact": True})
        await fake.report(MOTION, {"occupancy": True})
        unsubscribe()
        unsubscribe()
        await fake.report(DOOR, {"contact": False})

    assert sorted(seen, key=str) == [("async", True), ("sync", False), ("sync", True)]


async def test_failing_handlers_are_logged(
    fake: FakeZ2M, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(event: Event) -> None:
        raise RuntimeError("boom")

    async def broken_async(event: Event) -> None:
        raise RuntimeError("async boom")

    async with fake.client() as z2m:
        z2m.on(Temperature, broken)
        z2m.on(Temperature, broken_async)
        stream = z2m.events(Temperature)
        await fake.report(KLIMA, {"temperature": 5})

        assert len(await _drain(stream)) == 1
    assert "boom" in caplog.text
    assert "async boom" in caplog.text


def test_rejects_unknown_filter_kinds() -> None:
    fake = FakeZ2M()
    with pytest.raises(TypeError):
        fake.client().events(int)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type] -- the wrong kind is the input under test


async def test_value_changes_dump_to_json(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(Temperature)
        await fake.report(KLIMA, {"temperature": 19.5})
        event = (await _drain(stream))[0]

    dumped = event.model_dump(mode="json")
    assert dumped["capability"]["key"] == "temperature"
    assert dumped["capability"]["value"] == 19.5
    assert (dumped["old"], dumped["new"], dumped["device"]["name"]) == (
        None,
        19.5,
        KLIMA,
    )


def _describe(event: AnyEvent) -> str:
    match event:
        case ValueChanged(device, Temperature(unit=unit), old, new):
            return f"{device.name}: {old} -> {new} {unit}"
        case ValueChanged(device, capability, _, new):
            return f"{device.name}: {capability.name} = {new}"
        case AvailabilityChanged(device, available):
            return f"{device.name} available={available}"
        case DeviceAdded(device) | DeviceRemoved(device) | DeviceUpdated(device):
            return f"{event.type}: {device.name}"
        case DeviceRenamed(device, old_name):
            return f"{old_name} -> {device.name}"
        case (
            StateReported()
            | Action()
            | ConnectionLost()
            | ConnectionRestored()
            | Resynced()
            | BridgeStateChanged()
            | MessageSkipped()
        ):
            return str(event.type)
        case _:
            assert_never(event)


async def test_events_dispatch_with_match(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(device=KLIMA)
        await fake.report(KLIMA, {"temperature": 21, "humidity": 40})
        await fake.set_availability(KLIMA, online=True)

        lines = [_describe(e) for e in await _drain(stream)]

    assert lines == [
        "state_reported",
        "arbeitszimmer/klima: None -> 21.0 °C",
        "arbeitszimmer/klima: humidity = 40.0",
        "arbeitszimmer/klima available=True",
    ]


async def test_events_round_trip_through_json(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events()
        await fake.report(KLIMA, {"temperature": 19.5})
        fake.rename_device(DOOR, "flur/haustuer")
        await fake.settle()
        sent = await _drain(stream)

    adapter: TypeAdapter[list[AnyEvent]] = TypeAdapter(list[AnyEvent])
    received = adapter.validate_json(adapter.dump_json(sent))

    assert [type(e) for e in received] == [type(e) for e in sent]
    match received:
        case [
            StateReported(_, {"temperature": 19.5}) as report,
            ValueChanged(_, Temperature() as capability, None, 19.5),
            DeviceRenamed(device, old_name),
        ]:
            assert report.value(Temperature) == 19.5
            assert capability.key == "temperature"
            assert (device.name, old_name) == ("flur/haustuer", DOOR)
        case _:
            pytest.fail(f"unexpected events: {received!r}")


async def test_marks_values_replayed_on_connect_as_retained(fake: FakeZ2M) -> None:
    await fake.report(KLIMA, {"temperature": 19.0}, retain=True)
    z2m = fake.client()
    stream = z2m.events(Temperature)

    async with z2m:
        await fake.report(KLIMA, {"temperature": 20.0})
        events = [e for e in await _drain(stream) if isinstance(e, ValueChanged)]

    assert [(e.new, e.retained) for e in events] == [(19.0, True), (20.0, False)]


async def test_queued_events_keep_the_state_they_were_emitted_with(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(Temperature, device=KLIMA)
        await fake.report(KLIMA, {"temperature": 20.0})
        await fake.report(KLIMA, {"temperature": 21.0})

        events = [e for e in await _drain(stream) if isinstance(e, ValueChanged)]

    assert [e.device_state.values["temperature"] for e in events] == [20.0, 21.0]
    assert [e.device.temperature.value for e in events] == [21.0, 21.0]


async def test_event_round_trip_preserves_device_state_and_typed_readings(
    fake: FakeZ2M,
) -> None:
    lamp = "wohnzimmer/stehlampe"
    plug = "arbeitszimmer/schreibtisch-steckdose"
    async with fake.client() as z2m:
        await fake.set_availability(lamp, online=True)
        await fake.report(lamp, {"state": "OFF", "brightness": 100})
        await fake.report(plug, {"power": 10})
        stream = z2m.events(Light, PowerMeter)
        await fake.report(lamp, {"state": "ON"})
        await fake.report(plug, {"power": 20})
        sent = await _drain(stream)

    adapter: TypeAdapter[list[AnyEvent]] = TypeAdapter(list[AnyEvent])
    received = adapter.validate_json(adapter.dump_json(sent))
    light, meter = received
    assert isinstance(light, ValueChanged)
    assert isinstance(meter, ValueChanged)
    assert isinstance(light.old, LightState) and light.old.is_on is False
    assert isinstance(light.new, LightState) and light.new.is_on is True
    assert isinstance(meter.old, PowerReading) and meter.old.power == 10
    assert isinstance(meter.new, PowerReading) and meter.new.power == 20
    assert light.device.available is True
    assert light.device.light.value == light.capability.value == light.new
    assert meter.device.power_meter.value == meter.capability.value == meter.new
    assert light.capability.updated_at is not None
    assert [event.model_dump(mode="json") for event in received] == [
        event.model_dump(mode="json") for event in sent
    ]

    legacy = light.model_dump(mode="json", exclude={"device_state"})
    decoded = TypeAdapter(AnyEvent).validate_python(legacy)
    assert isinstance(decoded, ValueChanged)
    assert decoded.new == light.new


async def test_serializes_device_events_at_the_time_of_the_event(fake: FakeZ2M) -> None:
    later = AT + timedelta(seconds=1)
    adapter: TypeAdapter[list[AnyEvent]] = TypeAdapter(list[AnyEvent])
    async with fake.client() as z2m:
        stream = z2m.events(StateReported, ValueChanged, device=KLIMA)
        await fake.report(KLIMA, {"temperature": 20, "last_seen": AT.isoformat()})
        events = await _drain(stream)
        original = adapter.dump_json(events)

        await fake.set_availability(KLIMA, online=True)
        await fake.report(KLIMA, {"temperature": 21, "last_seen": later.isoformat()})
        delayed = adapter.dump_json(events)

    report, change = events
    assert isinstance(report, StateReported)
    assert isinstance(change, ValueChanged)
    assert report.device.available is True
    assert report.device.last_seen == later
    assert change.capability.value == 21
    assert delayed == original
    assert adapter.dump_json(adapter.validate_json(delayed)) == delayed
