import asyncio
from typing import Any

import pytest

from tests.conftest import AT
from z2mify import (
    Z2M,
    AnyEvent,
    BridgeStateChanged,
    ConnectionFailed,
    ConnectionLost,
    ConnectionRestored,
    DeviceAdded,
    DeviceNotFound,
    NotReady,
    Resynced,
    StateReported,
    Z2MError,
)
from z2mify.testing import FakeZ2M, numeric

KLIMA = "arbeitszimmer/klima"
SYNC_TOPIC = "z2mify/sync/test"


class _DelayedEcho(FakeZ2M):
    def __init__(self) -> None:
        super().__init__()
        self.markers: asyncio.Queue[bytes] = asyncio.Queue()

    def handle_client_publish(
        self, topic: str, payload: bytes, *, retain: bool
    ) -> None:
        if topic == SYNC_TOPIC:
            assert not retain
            self.markers.put_nowait(payload)
        else:
            super().handle_client_publish(topic, payload, retain=retain)

    async def next_marker(self) -> bytes:
        async with asyncio.timeout(1):
            return await self.markers.get()


@pytest.fixture
def fake(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> FakeZ2M:
    return FakeZ2M(devices=bridge_devices, groups=bridge_groups)


async def test_entering_waits_for_the_registry(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        assert z2m.connected
        assert KLIMA in z2m.devices.names
        assert z2m.group("wohnzimmer").name == "wohnzimmer"
        assert "arbeitszimmer" in z2m.rooms()
    assert not z2m.connected


async def test_retained_state_is_loaded_before_entering(fake: FakeZ2M) -> None:
    await fake.report(KLIMA, {"temperature": 20.5})
    await fake.set_availability(KLIMA, online=True)

    async with fake.client() as z2m:
        klima = z2m.device(KLIMA)
        assert klima.temperature.value == 20.5
        assert klima.available is True


async def test_cancelling_startup_during_retained_settle_closes_session() -> None:
    fake = FakeZ2M()
    fake.add_device("sensor", ieee="0x0000000000000001")
    fake.publish("zigbee2mqtt/bridge/groups", b"", retain=True)
    z2m = fake.client(ready_timeout=0.1)
    stream = z2m.events(DeviceAdded)
    startup = asyncio.create_task(z2m.connect())
    try:
        async with asyncio.timeout(1):
            await anext(stream)
        await fake.settle()
        assert not startup.done()
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(1):
                await startup
        assert not z2m.connected

        fake.publish("zigbee2mqtt/bridge/devices", b"", retain=True)
        with pytest.raises(NotReady):
            await z2m.connect()

        fake.rename_device("sensor", "renamed")
        fake.publish("zigbee2mqtt/bridge/groups", b"[]", retain=True)
        async with z2m:
            assert z2m.devices.names == ["renamed"]
    finally:
        await z2m.close()


async def test_state_updates_are_read_synchronously(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        await fake.report(KLIMA, {"humidity": 45.0})
        await fake.report(KLIMA, {"pressure": 1001})

        state = z2m.device(KLIMA).state
        assert state.raw == {"humidity": 45.0, "pressure": 1001}
        assert z2m.device(ieee="0x00158d0000000002").pressure.value == 1001.0


async def test_works_without_a_context_manager(fake: FakeZ2M) -> None:
    z2m = fake.client()
    await z2m.connect()
    try:
        with pytest.raises(Z2MError, match="Already connected"):
            await z2m.connect()
        with pytest.raises(DeviceNotFound):
            z2m.device("nope")
    finally:
        await z2m.close()


async def test_raises_not_ready_without_zigbee2mqtt() -> None:
    silent = FakeZ2M(publish_registry=False)

    with pytest.raises(NotReady, match="bridge/devices"):
        async with silent.client(ready_timeout=0.05):
            pass


async def test_raises_connection_failed_when_the_broker_is_down(fake: FakeZ2M) -> None:
    fake.online = False

    with pytest.raises(ConnectionFailed):
        await fake.client().connect()


async def test_uses_a_custom_base_topic() -> None:
    fake = FakeZ2M(base_topic="z2m-test")
    fake.add_device("sensor", exposes=[numeric("temperature")])

    async with fake.client() as z2m:
        await fake.report("sensor", {"temperature": 3})
        assert z2m.device("sensor").temperature.value == 3.0


async def test_follows_renames_and_new_devices(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        held = z2m.device(KLIMA)
        await fake.report(KLIMA, {"temperature": 22.0})
        fake.rename_device(KLIMA, "buero/klima")
        ieee = fake.add_device("keller/klima", exposes=[numeric("humidity")])
        await fake.settle()

        assert z2m.device("buero/klima").temperature.value == 22.0
        assert z2m.device(ieee=ieee).name == "keller/klima"
        await fake.report("buero/klima", {"temperature": 23.0})
        assert held.temperature.value == 23.0


async def test_skips_malformed_payloads(
    fake: FakeZ2M, caplog: pytest.LogCaptureFixture
) -> None:
    async with fake.client() as z2m:
        fake.publish(f"zigbee2mqtt/{KLIMA}", b"{not json")
        fake.publish(f"zigbee2mqtt/{KLIMA}/availability", b"maybe")
        fake.publish("zigbee2mqtt/bridge/devices", b"[]]")
        await fake.report(KLIMA, {"temperature": 1.0})

        assert z2m.device(KLIMA).temperature.value == 1.0
    assert caplog.text.count("Skipping malformed payload") == 3


async def test_loads_valid_entries_alongside_malformed_entries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeZ2M()
    fake.publish(
        "zigbee2mqtt/bridge/devices",
        b'[{"ieee_address":"0x0000000000000001","friendly_name":"valid"},'
        b'null,{"ieee_address":"0x0000000000000002","friendly_name":"invalid",'
        b'"definition":{"exposes":[{"type":[]}]}}]',
        retain=True,
    )
    fake.publish(
        "zigbee2mqtt/bridge/groups",
        b'[{"id":1,"friendly_name":"group"},null]',
        retain=True,
    )
    async with fake.client() as z2m:
        assert z2m.devices.names == ["valid"]
        assert [group.name for group in z2m.groups] == ["group"]
        fake.publish("zigbee2mqtt/bridge/devices", b"[null]")
        fake.publish("zigbee2mqtt/bridge/groups", b"[null]")
        await fake.settle()
        assert z2m.devices.names == ["valid"]
        assert [group.name for group in z2m.groups] == ["group"]
    assert caplog.text.count("Skipping malformed device entry") == 3
    assert caplog.text.count("Skipping malformed group entry") == 2


async def test_rejects_nonfinite_reports_without_poisoning_state(
    fake: FakeZ2M, caplog: pytest.LogCaptureFixture
) -> None:
    async with fake.client() as z2m:
        battery = z2m.device(KLIMA).battery
        await fake.report(KLIMA, {"battery": 50})
        fake.publish(f"zigbee2mqtt/{KLIMA}", b'{"battery":1e309}')
        await fake.settle()
        assert battery.value == 50
        await fake.report(KLIMA, {"battery": 75})
        assert battery.value == 75
    assert "State contains a non-finite number" in caplog.text


async def test_reads_bare_availability_payloads(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        fake.publish(f"zigbee2mqtt/{KLIMA}/availability", b"offline")
        await fake.settle()

        assert z2m.device(KLIMA).available is False


async def test_reconnects_and_refreshes_from_retained_messages(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        stream = z2m.events(event=(ConnectionLost, ConnectionRestored))
        fake.online = False
        await fake.drop_connections()
        assert not z2m.connected
        await fake.report(KLIMA, {"temperature": 18.0})
        fake.online = True

        async with asyncio.timeout(2):
            lost = await anext(stream)
            restored = await anext(stream)

        assert (type(lost), type(restored)) == (ConnectionLost, ConnectionRestored)
        assert lost == ConnectionLost(
            at=lost.at, reason="FakeZ2M dropped the connection"
        )
        assert z2m.connected
        await fake.settle()
        assert z2m.device(KLIMA).temperature.value == 18.0


async def test_follows_the_zigbee2mqtt_bridge_state(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        bridge = z2m.events(BridgeStateChanged)
        by_device = z2m.events(BridgeStateChanged, device=KLIMA)
        assert z2m.bridge_online is True

        await fake.set_bridge_state(online=False)

        async with asyncio.timeout(1):
            event = await anext(bridge)
        assert event == BridgeStateChanged(at=event.at, online=False)
        assert z2m.bridge_online is False
        assert z2m.connected
        by_device.close()
        assert [e async for e in by_device] == []


async def test_forgets_the_bridge_state_while_disconnected(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        lost = z2m.events(ConnectionLost)
        bridge = z2m.events(BridgeStateChanged)
        fake.online = False
        await fake.drop_connections()

        async with asyncio.timeout(1):
            await anext(lost)
        assert z2m.bridge_online is None

        fake.online = True
        async with asyncio.timeout(2):
            event = await anext(bridge)
        assert event == BridgeStateChanged(at=event.at, online=True)
        assert z2m.bridge_online is True
    assert z2m.bridge_online is None


async def test_resynced_follows_the_retained_messages_of_a_reconnect(
    fake: FakeZ2M,
) -> None:
    async with fake.client() as z2m:
        stream = z2m.events()
        fake.online = False
        await fake.drop_connections()
        await fake.report(KLIMA, {"temperature": 18.0})
        fake.online = True

        events = []
        async with asyncio.timeout(2):
            async for event in stream:
                events.append(event)
                if isinstance(event, Resynced):
                    break
        assert z2m.device(KLIMA).temperature.value == 18.0
        assert z2m.bridge_online is True

    types = [type(event) for event in events]
    assert types[:2] == [ConnectionLost, ConnectionRestored]
    assert types.count(Resynced) == 1
    assert BridgeStateChanged in types
    assert any(
        isinstance(event, StateReported) and event.retained for event in events[2:-1]
    )


async def test_only_the_current_session_marker_completes_retained_replay() -> None:
    broker = _DelayedEcho()
    broker.publish(SYNC_TOPIC, b"old", retain=True)
    z2m = broker.client(client_id="test")
    resynced: list[AnyEvent] = []
    z2m.on(Resynced, resynced.append)
    async with asyncio.timeout(2):
        try:
            async with asyncio.TaskGroup() as group:
                startup = group.create_task(z2m.connect())
                first = await broker.next_marker()
                await broker.settle()
                assert not startup.done()
                broker.publish(SYNC_TOPIC, first)

            await broker.drop_connections()
            second = await broker.next_marker()
            broker.publish(SYNC_TOPIC, first)
            await broker.settle()
            assert not resynced
            broker.publish(SYNC_TOPIC, second)
            await broker.settle()
            assert len(resynced) == 1
        finally:
            await z2m.close()


async def test_bridge_state_is_unknown_until_zigbee2mqtt_reports_it() -> None:
    fake = FakeZ2M(publish_registry=False)
    fake.publish("zigbee2mqtt/bridge/devices", b"[]", retain=True)
    fake.publish("zigbee2mqtt/bridge/groups", b"[]", retain=True)

    async with fake.client() as z2m:
        assert z2m.bridge_online is None


async def test_stamps_events_with_the_injected_clock(fake: FakeZ2M) -> None:
    async with fake.client(clock=lambda: AT) as z2m:
        stream = z2m.events(device=KLIMA)
        await fake.report(KLIMA, {"temperature": 17.0})

        async with asyncio.timeout(1):
            event = await anext(stream)

        assert event.at == AT
        assert z2m.device(KLIMA).temperature.updated_at == AT


async def test_commands_fail_while_disconnected(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        plug = z2m.device("arbeitszimmer/schreibtisch-steckdose")
    with pytest.raises(ConnectionFailed):
        await plug.switch.on()


def test_builds_an_mqtt_client_from_a_url() -> None:
    z2m = Z2M(
        "mqtts://user:secret@broker.example:8884", password="override", client_id="me"
    )

    assert z2m.client_id == "me"
    assert z2m.base_topic == "zigbee2mqtt"


async def test_survives_unexpected_errors_while_handling(
    fake: FakeZ2M, caplog: pytest.LogCaptureFixture
) -> None:
    async with fake.client() as z2m:

        def explode(event: object) -> None:
            raise RuntimeError("handler bug")

        # A handler error is contained by the bus; a registry error by the client.
        z2m.on(None, explode)
        fake.publish(
            "zigbee2mqtt/bridge/groups",
            b'[{"id": 1, "friendly_name": "x", "members": [{"ieee_address": 5}]}]',
        )
        await fake.report(KLIMA, {"temperature": 4.0})

        assert z2m.device(KLIMA).temperature.value == 4.0
        assert z2m.connected


async def test_unexpected_connect_errors_become_connection_failed() -> None:
    class Broken(FakeZ2M):
        def connect(self):
            raise OSError("tls handshake")

    with pytest.raises(ConnectionFailed, match="tls handshake"):
        await Broken().client().connect()
