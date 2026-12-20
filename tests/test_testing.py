import json

import pytest

from z2mify.testing import FakeZ2M, numeric


def _published_entry(fake: FakeZ2M):
    (registry,) = fake.retained("zigbee2mqtt/bridge/devices")
    (entry,) = json.loads(registry.payload)
    return entry


def test_update_device_changes_only_the_named_fields() -> None:
    fake = FakeZ2M()
    fake.add_device(
        "relay",
        type="Router",
        power_source="Mains (single phase)",
        endpoints={"1": {"name": "left"}},
    )
    before = _published_entry(fake)

    fake.update_device("relay", supported=False, disabled=True)

    assert _published_entry(fake) == {**before, "supported": False, "disabled": True}


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"type": "Router"}, id="type"),
        pytest.param({"power_source": "Mains (single phase)"}, id="power-source"),
        pytest.param({"supported": False}, id="supported"),
        pytest.param({"disabled": True}, id="disabled"),
        pytest.param({"interview_completed": False}, id="interview-completed"),
        pytest.param({"endpoints": {"1": {"name": "left"}}}, id="endpoints"),
    ],
)
def test_added_and_updated_devices_publish_each_field(changes) -> None:
    added = FakeZ2M()
    added.add_device("relay", ieee="0x0000000000000001", **changes)
    updated = FakeZ2M()
    updated.add_device("relay", ieee="0x0000000000000001")
    updated.update_device("relay", **changes)

    assert _published_entry(added).items() >= changes.items()
    assert _published_entry(updated) == _published_entry(added)


def test_device_without_exposes_has_no_definition_until_an_update() -> None:
    fake = FakeZ2M()
    fake.add_device("sensor", exposes=None)
    assert _published_entry(fake)["definition"] is None

    fake.update_device("sensor", exposes=[numeric("temperature")])

    assert _published_entry(fake)["definition"]["exposes"] == [numeric("temperature")]


async def test_client_resolves_rooms_like_a_real_client() -> None:
    fake = FakeZ2M()
    fake.add_device("desk_sensor")
    async with (
        fake.client(rooms={"desk_sensor": "office"}) as by_mapping,
        fake.client(rooms=lambda device: device.name.partition("_")[0]) as by_callable,
    ):
        assert by_mapping.device("desk_sensor").room == "office"
        assert by_callable.device("desk_sensor").room == "desk"
