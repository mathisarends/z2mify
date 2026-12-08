import json
from typing import Any

import pytest

from z2mify.cli import main, render_devices
from z2mify.testing import FakeZ2M


@pytest.fixture
def fake(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> FakeZ2M:
    return FakeZ2M(devices=bridge_devices, groups=bridge_groups)


async def test_lists_devices_with_capabilities_and_rooms(fake: FakeZ2M) -> None:
    await fake.report("arbeitszimmer/klima", {"temperature": 21.5})
    await fake.report("wohnzimmer/stehlampe", {"state": "ON", "brightness": 254})
    await fake.set_availability("arbeitszimmer/klima", online=True)

    async with fake.client() as z2m:
        text = await render_devices(z2m)

    assert "arbeitszimmer/klima  (online, room arbeitszimmer)" in text
    assert "  Aqara WSDCGQ11LM  0x00158d0000000002" in text
    assert "  temperature: 21.5 °C" in text
    assert "  humidity: -" in text
    assert "  light: is_on=True, brightness=1.0" in text
    assert "  raw: presence, illuminance" not in text
    assert "not usable" in text
    assert "Coordinator" not in text


async def test_prints_json(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        devices = json.loads(await render_devices(z2m, as_json=True, include_all=True))

    assert devices[0]["name"] == "0x000d6f000000000a"
    assert "Coordinator" in [d["name"] for d in devices]


async def test_reports_an_empty_registry() -> None:
    async with FakeZ2M().client() as z2m:
        assert await render_devices(z2m) == "No devices."


def test_reports_connection_errors(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["devices", "--url", "mqtt://127.0.0.1:1", "--timeout", "2"])

    assert code == 1
    assert "z2mify:" in capsys.readouterr().err
