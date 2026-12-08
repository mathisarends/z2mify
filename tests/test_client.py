import asyncio
from typing import Any

import pytest

from z2mify import (
    Z2M,
    ConnectionFailed,
    ConnectionLost,
    ConnectionRestored,
    DeviceNotFound,
    NotReady,
    Z2MError,
)
from z2mify.testing import FakeZ2M, numeric

KLIMA = "arbeitszimmer/klima"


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
        assert z2m.connected
        await fake.settle()
        assert z2m.device(KLIMA).temperature.value == 18.0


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
