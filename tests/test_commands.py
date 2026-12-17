import asyncio
import json
from typing import Any

import pytest

from z2mify import (
    CapabilityNotWritable,
    CommandTimeout,
    ConnectionFailed,
    Switch,
    Z2MError,
)
from z2mify.testing import FakeZ2M, light, numeric, switch

PLUG = "arbeitszimmer/schreibtisch-steckdose"
WALL = "kueche/wandschalter"
LAMP = "wohnzimmer/stehlampe"
PRESENCE = "wohnzimmer/praesenz"


@pytest.fixture
def fake(
    bridge_devices: list[dict[str, Any]], bridge_groups: list[dict[str, Any]]
) -> FakeZ2M:
    return FakeZ2M(devices=bridge_devices, groups=bridge_groups)


async def test_switches_publish_to_the_set_topic(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        plug = z2m.device(PLUG).switch
        await plug.on()
        await plug.off()
        await plug.toggle()

    assert fake.commands == [
        (PLUG, "set", {"state": "ON"}),
        (PLUG, "set", {"state": "OFF"}),
        (PLUG, "set", {"state": "TOGGLE"}),
    ]


async def test_confirmed_commands_wait_for_the_state_topic(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        plug = z2m.device(PLUG).switch
        await plug.on(confirm=True)
        assert plug.is_on is True
        await plug.toggle(confirm=True)
        assert plug.is_on is False
        assert fake.commands[-1] == (PLUG, "set", {"state": "OFF"})


async def test_unconfirmed_state_raises_command_timeout(fake: FakeZ2M) -> None:
    fake.respond_to_commands = False
    async with fake.client(command_timeout=0.05) as z2m:
        with pytest.raises(CommandTimeout, match="state"):
            await z2m.device(PLUG).switch.on(confirm=True)


async def test_switch_confirmation_requires_a_new_state_report(fake: FakeZ2M) -> None:
    fake.respond_to_commands = False
    async with fake.client() as z2m, asyncio.TaskGroup() as tasks:
        await fake.report(PLUG, {"state": "ON"})
        confirmation = tasks.create_task(z2m.device(PLUG).switch.on(confirm=True))
        await fake.settle()
        fake.publish(f"{fake.base_topic}/{PLUG}", b'{"power": 10}')
        await fake.settle()
        assert not confirmation.done()
        await fake.report(PLUG, {"state": "ON"})
        async with asyncio.timeout(1):
            await confirmation


async def test_addresses_switch_endpoints(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        await z2m.device(WALL).switches["right"].on(confirm=True)

        assert z2m.device(WALL).get(Switch, "right").is_on is True
        assert z2m.device(WALL).switches["left"].is_on is None
    assert fake.commands == [(WALL, "set", {"state_right": "ON"})]


async def test_lights_take_friendly_units(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        lamp = z2m.device(LAMP).light
        await lamp.turn_on(brightness=0.6, color_temp=2700, transition=2, confirm=True)
        await lamp.turn_on(color="#ff8800")
        await lamp.turn_on(color=(0.3, 0.4))
        await lamp.turn_off(transition=1)
        await fake.settle()

        assert lamp.is_on is False
        assert lamp.brightness == pytest.approx(0.6, abs=0.01)
        assert lamp.color_temp == 2703

    assert [command.payload for command in fake.commands] == [
        {"state": "ON", "brightness": 152, "color_temp": 370, "transition": 2},
        {"state": "ON", "color": {"hex": "#ff8800"}},
        {"state": "ON", "color": {"x": 0.3, "y": 0.4}},
        {"state": "OFF", "transition": 1},
    ]


async def test_light_toggle_follows_the_current_state(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        lamp = z2m.device(LAMP).light
        await lamp.toggle(confirm=True)
        assert lamp.is_on is True
        await lamp.toggle(confirm=True)
        assert lamp.is_on is False


@pytest.mark.parametrize("color", ["#ff0000", (0.7006, 0.2993)])
async def test_light_confirmation_requires_the_matching_color(
    fake: FakeZ2M, color: str | tuple[float, float]
) -> None:
    fake.respond_to_commands = False
    async with fake.client() as z2m, asyncio.TaskGroup() as tasks:
        lamp = z2m.device(LAMP).light
        confirmation = tasks.create_task(lamp.turn_on(color=color, confirm=True))
        await fake.settle()
        await fake.report(LAMP, {"state": "ON"})
        assert not confirmation.done()
        await fake.report(LAMP, {"color": {"x": 0.3, "y": 0.4}})
        assert not confirmation.done()
        await fake.report(LAMP, {"color": {"x": 0.7006, "y": 0.2993}})
        async with asyncio.timeout(1):
            await confirmation


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"brightness": 1.5}, "brightness"),
        ({"color_temp": 1500}, r"within \(2000, 6667\) K"),
        ({"color_temp": 0}, "color_temp"),
        ({"color": "orange"}, "color"),
        ({"color": (1.5, 0.2)}, "CIE"),
        ({"transition": -1}, "transition"),
    ],
)
async def test_invalid_light_input_publishes_nothing(
    fake: FakeZ2M, options: dict[str, Any], message: str
) -> None:
    async with fake.client() as z2m:
        with pytest.raises(ValueError, match=message):
            await z2m.device(LAMP).light.turn_on(**options)
    assert fake.commands == []


async def test_lights_without_features_reject_them(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        reader = z2m.device("wohnzimmer/leselampe").light
        with pytest.raises(ValueError, match="colour"):
            await reader.turn_on(color="#ffffff")
    assert fake.commands == []


async def test_groups_share_light_controls(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        group = z2m.group("wohnzimmer")
        await group.light.turn_on(brightness=1.0, confirm=True)

        assert group.light.is_on is True
        assert z2m.device(LAMP).light.brightness == 1.0
        with pytest.raises(ValueError, match="color_temp"):
            await group.light.turn_on(color_temp=7000)
        await group.light.turn_off()

    assert fake.commands[0] == ("wohnzimmer", "set", {"state": "ON", "brightness": 254})


async def test_endpoint_sensors_preserve_group_controls() -> None:
    fake = FakeZ2M()
    fake.add_device(
        "module",
        exposes=[switch(), light(), numeric("co2", endpoint="left")],
        endpoints={"1": {"name": "left"}},
    )
    fake.add_group("room", ["module"])
    async with fake.client() as client:
        group = client.group("room")
        await group.switch.on()
        await group.light.turn_off()
    assert fake.commands == [
        ("room", "set", {"state": "ON"}),
        ("room", "set", {"state": "OFF"}),
    ]


async def test_group_prefers_endpoint_controls_per_kind() -> None:
    fake = FakeZ2M()
    readonly = switch(endpoint="left")
    readonly["features"][0]["access"] = 1
    fake.add_device(
        "module",
        exposes=[switch(), light(), readonly],
        endpoints={"1": {"name": "left"}},
    )
    fake.add_group("room", ["module"])
    async with fake.client() as client:
        group = client.group("room")
        assert not group.has(Switch)
        await group.light.turn_off()
    assert fake.commands == [("room", "set", {"state": "OFF"})]


async def test_group_toggle_is_confirmed_in_any_case(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        group = z2m.group("wohnzimmer")
        await group.set({"state": "ON"}, confirm=True)
        await group.set({"state": "toggle"}, confirm=True)

        assert z2m.device(LAMP).light.is_on is False


async def test_device_specific_toggle_values_are_confirmed_by_any_report() -> None:
    fake = FakeZ2M(respond_to_commands=False)
    flip = {
        "type": "binary",
        "name": "state",
        "property": "state",
        "access": 7,
        "value_on": "ON",
        "value_off": "OFF",
        "value_toggle": "FLIP",
    }
    fake.add_device("relais", exposes=[flip, numeric("level", access=7)])
    async with fake.client() as z2m, asyncio.TaskGroup() as tasks:
        confirmation = tasks.create_task(
            z2m.device("relais").set({"state": "FLIP", "level": 3}, confirm=True)
        )
        await fake.settle()
        await fake.report("relais", {"state": "ON", "level": 2})
        await fake.settle()
        assert not confirmation.done()
        await fake.report("relais", {"level": 3})
        async with asyncio.timeout(1):
            await confirmation


async def test_raw_set_confirms_preset_and_other_keys(fake: FakeZ2M) -> None:
    fake.respond_to_commands = False
    async with fake.client() as client, asyncio.TaskGroup() as tasks:
        command: dict[str, str | int] = {"color_temp": "warmest", "brightness": 127}
        confirmation = tasks.create_task(client.device(LAMP).set(command, confirm=True))
        await fake.settle()
        await fake.report(LAMP, {"color_temp": 500})
        assert not confirmation.done()
        await fake.report(LAMP, {"brightness": 127})
        async with asyncio.timeout(1):
            await confirmation
    assert fake.commands == [(LAMP, "set", command)]


async def test_raw_set_confirms_without_unreported_options(fake: FakeZ2M) -> None:
    fake.respond_to_commands = False
    command: dict[str, str | int] = {"state": "ON", "transition": 2}
    async with fake.client() as client, asyncio.TaskGroup() as tasks:
        for name in (LAMP, "wohnzimmer"):
            target = client.device(LAMP) if name == LAMP else client.group(name)
            confirmation = tasks.create_task(target.set(command, confirm=True))
            await fake.settle()
            assert not confirmation.done()
            await fake.report(name, {"state": "ON"})
            async with asyncio.timeout(1):
                await confirmation
    assert [sent.payload for sent in fake.commands] == [command, command]


async def test_raw_set_confirms_unadvertised_keys_on_their_own(fake: FakeZ2M) -> None:
    async with fake.client(command_timeout=0.05) as client:
        lamp = client.device(LAMP)
        await lamp.set({"hidden": 1}, confirm=True)
        fake.respond_to_commands = False
        with pytest.raises(CommandTimeout, match="hidden"):
            await lamp.set({"hidden": 2}, confirm=True)


async def test_write_only_commands_cannot_be_confirmed(fake: FakeZ2M) -> None:
    async with fake.client() as client:
        lamp = client.device(LAMP)
        with pytest.raises(ValueError, match="effect"):
            await lamp.set({"effect": "blink"}, confirm=True)
        assert fake.commands == []
        await lamp.set({"effect": "blink"})
    assert fake.commands == [(LAMP, "set", {"effect": "blink"})]


async def test_raw_set_validates_known_keys(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        presence = z2m.device(PRESENCE)
        await presence.set({"fading_time": 30, "unknown_key": "passes"}, confirm=True)

        with pytest.raises(ValueError, match="fading_time"):
            await presence.set({"fading_time": 1})
        with pytest.raises(CapabilityNotWritable, match="target_distance"):
            await presence.set({"target_distance": 1.0})
        await z2m.device(WALL).set({"state_left": "TOGGLE"}, confirm=True)

        assert presence.state.raw["fading_time"] == 30
    assert [command.payload for command in fake.commands] == [
        {"fading_time": 30, "unknown_key": "passes"},
        {"state_left": "TOGGLE"},
    ]


async def test_read_only_switches_raise(bridge_devices: list[dict[str, Any]]) -> None:
    fake = FakeZ2M()
    read_only = switch()
    read_only["features"][0]["access"] = 1
    fake.add_device("relay", exposes=[read_only])

    async with fake.client() as z2m:
        with pytest.raises(CapabilityNotWritable):
            await z2m.device("relay").switch.on()


async def test_refresh_requests_gettable_properties(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        await z2m.device(PLUG).refresh()
        await z2m.device("arbeitszimmer/klima").refresh()

    assert fake.commands == [
        (
            PLUG,
            "get",
            {
                "state": "",
                "power": "",
                "energy": "",
                "voltage": "",
                "current": "",
                "power_outage_memory": "",
            },
        ),
    ]


async def test_commands_follow_renames(fake: FakeZ2M) -> None:
    async with fake.client() as z2m:
        plug = z2m.device(PLUG)
        fake.rename_device(PLUG, "buero/steckdose")
        await fake.settle()
        await plug.switch.off()

    assert fake.commands == [("buero/steckdose", "set", {"state": "OFF"})]


async def test_detached_devices_cannot_send(fake: FakeZ2M) -> None:
    fake.add_device("solo", exposes=[numeric("temperature"), switch()])
    async with fake.client() as z2m:
        solo = z2m.device("solo")

    with pytest.raises(ConnectionFailed):
        await solo.switch.on()


async def test_removed_device_cannot_control_its_replacement() -> None:
    fake = FakeZ2M()
    fake.add_device("outlet", ieee="0x0000000000000001", exposes=[switch()])
    async with fake.client() as z2m:
        old = z2m.device("outlet").switch
        fake.remove_device("outlet")
        replacement = fake.add_device(
            "outlet", ieee="0x0000000000000002", exposes=[switch()]
        )
        await fake.report("outlet", {"state": "ON"})
        with pytest.raises(Z2MError, match="not attached"):
            await old.off()
        assert z2m.device(ieee=replacement).switch.value is True
    assert fake.commands == []


async def test_removed_group_cannot_control_its_replacement() -> None:
    fake = FakeZ2M()
    fake.add_device("outlet", ieee="0x0000000000000001", exposes=[switch()])
    fake.add_group("outlets", ["outlet"], group_id=1)
    async with fake.client() as z2m:
        old = z2m.group("outlets").switch
        groups_topic = f"{fake.base_topic}/bridge/groups"
        fake.publish(groups_topic, b"[]", retain=True)
        replacement = {
            "id": 2,
            "friendly_name": "outlets",
            "members": [{"ieee_address": "0x0000000000000001", "endpoint": 1}],
        }
        fake.publish(groups_topic, json.dumps([replacement]).encode(), retain=True)
        await fake.settle()
        with pytest.raises(Z2MError, match="not attached"):
            await old.off()
        assert z2m.group("outlets").id == 2
    assert fake.commands == []
