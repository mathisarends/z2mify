"""End-to-end against a real Mosquitto, simulating Zigbee2MQTT with aiomqtt.

Run with `Z2MIFY_TEST_BROKER=mqtt://localhost:1883 uv run pytest -m integration`.
"""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any

import aiomqtt
import pytest

from tests.conftest import load_fixture
from z2mify import (
    Z2M,
    AnyEvent,
    Climate,
    ClimateState,
    StateReported,
    Temperature,
    ValueChanged,
)
from z2mify.transport import BrokerAddress

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        "Z2MIFY_TEST_BROKER" not in os.environ, reason="Z2MIFY_TEST_BROKER is not set"
    ),
]

BASE = "z2mify-it"
KLIMA = "arbeitszimmer/klima"
PLUG = "arbeitszimmer/schreibtisch-steckdose"


@pytest.fixture
def url() -> str:
    return os.environ["Z2MIFY_TEST_BROKER"]


@pytest.fixture
async def bridge(
    url: str, bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> AsyncIterator[aiomqtt.Client]:
    address = BrokerAddress.parse(url)
    async with aiomqtt.Client(
        address.host, address.port, identifier="fake-z2m"
    ) as client:
        bridge_devices.extend(load_fixture("climate.json"))
        await client.publish(
            f"{BASE}/bridge/devices", json.dumps(bridge_devices), qos=1, retain=True
        )
        await client.publish(
            f"{BASE}/bridge/groups", json.dumps(bridge_groups), qos=1, retain=True
        )
        await client.publish(
            f"{BASE}/{KLIMA}", json.dumps({"temperature": 21.5}), qos=1, retain=True
        )
        try:
            yield client
        finally:
            for topic in (
                f"{BASE}/bridge/devices",
                f"{BASE}/bridge/groups",
                f"{BASE}/{KLIMA}",
            ):
                await client.publish(topic, b"", qos=1, retain=True)


async def test_reads_registry_state_and_events(
    url: str, bridge: aiomqtt.Client
) -> None:
    async with Z2M(url, base_topic=BASE, ready_timeout_seconds=5) as z2m:
        klima = z2m.device(KLIMA)
        assert klima.temperature.value == 21.5

        stream = z2m.events(device=KLIMA)
        await bridge.publish(
            f"{BASE}/{KLIMA}", json.dumps({"temperature": 22.0}), qos=1
        )
        async with asyncio.timeout(5):
            report = await anext(stream)
            event = await anext(stream)

        assert isinstance(report, StateReported)
        assert report.value(Temperature) == 22.0
        assert isinstance(event, ValueChanged)
        assert (event.old, event.new) == (21.5, 22.0)


async def test_sync_dispatches_a_report_before_the_broker_echo(
    url: str, bridge: aiomqtt.Client
) -> None:
    seen: list[AnyEvent] = []
    async with Z2M(url, base_topic=BASE, ready_timeout_seconds=5) as z2m:
        topic = f"z2mify/sync/{z2m.client_id}"
        await bridge.subscribe(topic, qos=1)
        z2m.on(StateReported, seen.append, device=KLIMA)
        await bridge.publish(f"{BASE}/{KLIMA}", b'{"temperature":23}', qos=1)
        await z2m.sync()
        (report,) = seen
        assert isinstance(report, StateReported)
        assert report.value(Temperature) == 23
        async with asyncio.timeout(5):
            marker = await anext(aiter(bridge.messages))
        assert marker.topic.value == topic
        assert marker.payload


async def test_publishes_commands(url: str, bridge: aiomqtt.Client) -> None:
    await bridge.subscribe(f"{BASE}/+/+/set", qos=1)
    async with Z2M(url, base_topic=BASE, ready_timeout_seconds=5) as z2m:
        await z2m.device(PLUG).switch.off()

        async with asyncio.timeout(5):
            message = await anext(aiter(bridge.messages))

    assert message.topic.value == f"{BASE}/{PLUG}/set"
    assert json.loads(bytes(message.payload)) == {"state": "OFF"}


async def test_two_clients_share_confirmed_climate_updates(
    url: str, bridge: aiomqtt.Client
) -> None:
    name = "office/thermostat"
    await bridge.subscribe(f"{BASE}/{name}/set", qos=1)
    async with (
        Z2M(url, base_topic=BASE) as writer,
        Z2M(url, base_topic=BASE) as reader,
        asyncio.timeout(5),
        asyncio.TaskGroup() as tasks,
    ):
        stream = reader.events(Climate, device=name)
        thermostat = writer.device(name).climate
        confirmation = tasks.create_task(thermostat.set_temperature(21.5, confirm=True))
        message = await anext(aiter(bridge.messages))
        payload = bytes(message.payload)
        assert json.loads(payload) == {"occupied_heating_setpoint": 21.5}
        assert not confirmation.done()
        await bridge.publish(f"{BASE}/{name}", payload, qos=1)
        event = await anext(stream)
        await confirmation
        assert isinstance(event, ValueChanged)
        assert event.new == thermostat.value == ClimateState(target_temperature=21.5)
