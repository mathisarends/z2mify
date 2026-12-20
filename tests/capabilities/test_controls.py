import pytest
from pydantic import TypeAdapter

from tests.conftest import load_fixture
from z2mify import (
    AnyEvent,
    CapabilityNotSupported,
    CapabilityNotWritable,
    Cover,
    CoverState,
    Fan,
    FanState,
    InvalidCommand,
    Lock,
    LockState,
    RawFeature,
    ValueChanged,
)
from z2mify.testing import FakeZ2M, binary, numeric

BLINDS = "office/blinds"
FAN = "office/fan"
DOOR = "office/door"


@pytest.fixture
def controls_bridge() -> FakeZ2M:
    return FakeZ2M(devices=load_fixture("controls.json"), cache_state=False)


async def test_binary_and_enum_covers_use_distinct_endpoint_commands(
    controls_bridge: FakeZ2M,
) -> None:
    async with controls_bridge.client() as client:
        (blinds,) = client.devices.with_capability(Cover)
        with pytest.raises(CapabilityNotSupported, match="endpoints"):
            _ = blinds.cover
        west = blinds.covers["west"]
        east = blinds.get(Cover, "east")
        await west.open(confirm=True)
        await west.set_position(65, confirm=True)
        await west.set_tilt(15, confirm=True)
        assert west.value == CoverState(state="OPEN", position=65, tilt=15)
        await west.stop(confirm=True)
        assert west.state == "OPEN"
        await east.close(confirm=True)
        assert east.state == "CLOSE"
        with pytest.raises(CapabilityNotWritable):
            await east.stop()
        with pytest.raises(CapabilityNotWritable):
            await east.set_tilt(50)
        with pytest.raises(CapabilityNotWritable):
            await east.set_position(50)
        with pytest.raises(InvalidCommand, match="position_west"):
            await west.set_position(101)
    assert controls_bridge.commands == [
        (BLINDS, "set", {"state_west": "OPEN"}),
        (BLINDS, "set", {"position_west": 65}),
        (BLINDS, "set", {"tilt_west": 15}),
        (BLINDS, "set", {"state_west": "STOP"}),
        (BLINDS, "set", {"shade": "DOWN"}),
    ]


async def test_fan_does_not_control_a_switch_on_the_same_device(
    controls_bridge: FakeZ2M,
) -> None:
    async with controls_bridge.client() as client:
        device = client.device(FAN)
        fan = device.fan
        await fan.on(confirm=True)
        await fan.set_mode("auto", confirm=True)
        assert fan.value == FanState(is_on=True, mode="auto")
        assert device.switch.is_on is None
        await fan.off(confirm=True)
        with pytest.raises(InvalidCommand, match="fan_mode"):
            await fan.set_mode("turbo")
        with pytest.raises(CapabilityNotWritable):
            await fan.set_speed(3)
    assert controls_bridge.commands == [
        (FAN, "set", {"fan_state": "ON"}),
        (FAN, "set", {"fan_mode": "auto"}),
        (FAN, "set", {"fan_state": "OFF"}),
    ]


async def test_speed_only_fan_does_not_invent_an_on_off_key() -> None:
    fake = FakeZ2M()
    speed = numeric("speed", access=7, value_min=1, value_max=5)
    fake.add_device(FAN, exposes=[{"type": "fan", "features": [speed]}])
    async with fake.client() as client:
        fan = client.device(FAN).fan
        await fan.set_speed(4, confirm=True)
        assert fan.speed == 4
        with pytest.raises(CapabilityNotWritable):
            await fan.on()
        with pytest.raises(InvalidCommand, match="speed"):
            await fan.set_speed(6)
    assert fake.commands == [(FAN, "set", {"speed": 4})]


async def test_lock_preserves_separate_bolt_feedback(controls_bridge: FakeZ2M) -> None:
    async with controls_bridge.client() as client:
        lock = client.device(DOOR).lock
        await lock.lock(confirm=True)
        assert lock.value == LockState(is_locked=True)
        await controls_bridge.report(DOOR, {"lock_state": "not_fully_locked"})
        assert lock.lock_state == "not_fully_locked"
        await lock.unlock(confirm=True)
        assert lock.is_locked is False
    assert controls_bridge.commands == [
        (DOOR, "set", {"bolt": "LOCK"}),
        (DOOR, "set", {"bolt": "UNLOCK"}),
    ]


async def test_controls_keep_typed_event_snapshots_and_raw_changes(
    controls_bridge: FakeZ2M,
) -> None:
    async with controls_bridge.client() as client:
        typed = client.events(Cover, Fan, Lock)
        raw = client.events(RawFeature)
        await controls_bridge.report(BLINDS, {"position_west": 50})
        await controls_bridge.report(FAN, {"fan_state": "ON"})
        await controls_bridge.report(DOOR, {"bolt": "UNLOCK"})
        await controls_bridge.report(FAN, {"fan_mode": "low"})
    assert [e.capability.name async for e in raw if isinstance(e, ValueChanged)] == [
        "position_west",
        "fan_state",
        "bolt",
        "fan_mode",
    ]
    adapter = TypeAdapter(list[AnyEvent])
    events = [e async for e in typed]
    restored = adapter.validate_json(adapter.dump_json(events))
    assert [e.new for e in restored if isinstance(e, ValueChanged)] == [
        CoverState(position=50),
        FanState(is_on=True),
        LockState(is_locked=False),
        FanState(is_on=True, mode="low"),
    ]
    assert adapter.dump_json(restored) == adapter.dump_json(events)


async def test_binary_control_distinguishes_boolean_and_integer_states() -> None:
    fake = FakeZ2M()
    fake.add_device(DOOR, exposes=[{"type": "lock", "features": [binary("state")]}])
    async with fake.client() as client:
        await fake.report(DOOR, {"state": 1})
        lock = client.device(DOOR).lock
        assert lock.is_locked is None
        with pytest.raises(CapabilityNotWritable):
            await lock.unlock()
    assert fake.commands == []
