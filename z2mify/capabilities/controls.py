"""Controls per endpoint, built from the exposes of a climate, cover, fan or lock."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, computed_field

from z2mify.capabilities.capability import Capability, CapabilityType
from z2mify.capabilities.values import as_float, is_on
from z2mify.errors import CapabilityNotWritable
from z2mify.exposes import BinaryExpose, EnumExpose, NumericExpose, key_of
from z2mify.features import Feature

type ControlField = BinaryExpose | NumericExpose | EnumExpose


class _EndpointControl(Capability):
    def _mode(self, expose: EnumExpose | None) -> str | None:
        raw = self._raw(key_of(expose))
        return raw if isinstance(raw, str) else None

    def _binary(self, expose: BinaryExpose | None) -> bool | None:
        if expose is None:
            return None
        return is_on(self._raw(expose.key), expose.value_on, expose.value_off)

    async def _set_binary(
        self, expose: BinaryExpose | None, *, on: bool, confirm: bool
    ) -> None:
        if expose is None:
            raise CapabilityNotWritable(f"{self.name} has no binary control")
        value = expose.value_on if on else expose.value_off
        await self._write(expose, value, confirm=confirm)

    async def _write(
        self, expose: ControlField | None, value: JsonValue, *, confirm: bool
    ) -> None:
        if expose is None:
            raise CapabilityNotWritable(f"{self.name} has no such control")
        await Feature(expose=expose).bound(self._live).set(value, confirm=confirm)


class ClimateState(BaseModel):
    """Temperatures use the units advertised by the thermostat."""

    model_config = ConfigDict(frozen=True)

    local_temperature: float | None = None
    target_temperature: float | None = None
    cooling_temperature: float | None = None
    system_mode: str | None = None
    running_state: str | None = None
    preset: str | None = None
    fan_mode: str | None = None


class Climate(_EndpointControl):
    """One climate endpoint. Heating and cooling setpoints are independent."""

    type: Literal[CapabilityType.CLIMATE] = CapabilityType.CLIMATE
    local_sensor: NumericExpose | None = None
    heating_setpoint: NumericExpose | None = None
    cooling_setpoint: NumericExpose | None = None
    mode_expose: EnumExpose | None = None
    running_state_expose: EnumExpose | None = None
    preset_expose: EnumExpose | None = None
    fan_mode_expose: EnumExpose | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return _keys(
            self.local_sensor,
            self.heating_setpoint,
            self.cooling_setpoint,
            self.mode_expose,
            self.running_state_expose,
            self.preset_expose,
            self.fan_mode_expose,
        )

    @computed_field
    @property
    def value(self) -> ClimateState:
        return ClimateState(
            local_temperature=self.local_temperature,
            target_temperature=self.target_temperature,
            cooling_temperature=self.cooling_temperature,
            system_mode=self.system_mode,
            running_state=self.running_state,
            preset=self.preset,
            fan_mode=self.fan_mode,
        )

    @property
    def local_temperature(self) -> float | None:
        return as_float(self._raw(key_of(self.local_sensor)))

    @property
    def target_temperature(self) -> float | None:
        return as_float(self._raw(key_of(self.heating_setpoint)))

    @property
    def cooling_temperature(self) -> float | None:
        return as_float(self._raw(key_of(self.cooling_setpoint)))

    @property
    def system_mode(self) -> str | None:
        return self._mode(self.mode_expose)

    @property
    def running_state(self) -> str | None:
        return self._mode(self.running_state_expose)

    @property
    def preset(self) -> str | None:
        return self._mode(self.preset_expose)

    @property
    def fan_mode(self) -> str | None:
        return self._mode(self.fan_mode_expose)

    async def set_temperature(
        self, temperature: float, *, confirm: bool = False
    ) -> None:
        """Set the current or occupied heating setpoint."""
        await self._write(self.heating_setpoint, temperature, confirm=confirm)

    async def set_cooling_temperature(
        self, temperature: float, *, confirm: bool = False
    ) -> None:
        await self._write(self.cooling_setpoint, temperature, confirm=confirm)

    async def set_mode(self, mode: str, *, confirm: bool = False) -> None:
        await self._write(self.mode_expose, mode, confirm=confirm)

    async def set_preset(self, preset: str, *, confirm: bool = False) -> None:
        await self._write(self.preset_expose, preset, confirm=confirm)

    async def set_fan_mode(self, mode: str, *, confirm: bool = False) -> None:
        await self._write(self.fan_mode_expose, mode, confirm=confirm)


class CoverState(BaseModel):
    model_config = ConfigDict(frozen=True)

    state: str | None = None
    position: float | None = None
    tilt: float | None = None


class Cover(_EndpointControl):
    type: Literal[CapabilityType.COVER] = CapabilityType.COVER
    state_expose: BinaryExpose | EnumExpose | None = None
    position_expose: NumericExpose | None = None
    tilt_expose: NumericExpose | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return _keys(self.state_expose, self.position_expose, self.tilt_expose)

    @computed_field
    @property
    def value(self) -> CoverState:
        return CoverState(state=self.state, position=self.position, tilt=self.tilt)

    @property
    def state(self) -> str | None:
        if isinstance(self.state_expose, BinaryExpose):
            return {True: "OPEN", False: "CLOSE", None: None}[
                self._binary(self.state_expose)
            ]
        return self._mode(self.state_expose)

    @property
    def position(self) -> float | None:
        return as_float(self._raw(key_of(self.position_expose)))

    @property
    def tilt(self) -> float | None:
        return as_float(self._raw(key_of(self.tilt_expose)))

    async def open(self, *, confirm: bool = False) -> None:
        await self._move("OPEN", confirm=confirm)

    async def close(self, *, confirm: bool = False) -> None:
        await self._move("CLOSE", confirm=confirm)

    async def stop(self, *, confirm: bool = False) -> None:
        await self._move("STOP", confirm=confirm)

    async def set_position(self, position: float, *, confirm: bool = False) -> None:
        await self._write(self.position_expose, position, confirm=confirm)

    async def set_tilt(self, tilt: float, *, confirm: bool = False) -> None:
        await self._write(self.tilt_expose, tilt, confirm=confirm)

    async def _move(self, command: str, *, confirm: bool) -> None:
        state = self.state_expose
        if isinstance(state, BinaryExpose):
            if command == "STOP":
                raise CapabilityNotWritable(f"{self.name} has no stop command")
            await self._set_binary(state, on=command == "OPEN", confirm=confirm)
        else:
            await self._write(state, command, confirm=confirm)


class FanState(BaseModel):
    model_config = ConfigDict(frozen=True)

    is_on: bool | None = None
    mode: str | None = None
    speed: float | None = None


class Fan(_EndpointControl):
    type: Literal[CapabilityType.FAN] = CapabilityType.FAN
    state_expose: BinaryExpose | None = None
    mode_expose: EnumExpose | None = None
    speed_expose: NumericExpose | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return _keys(self.state_expose, self.mode_expose, self.speed_expose)

    @computed_field
    @property
    def value(self) -> FanState:
        return FanState(is_on=self.is_on, mode=self.mode, speed=self.speed)

    @property
    def is_on(self) -> bool | None:
        return self._binary(self.state_expose)

    @property
    def mode(self) -> str | None:
        return self._mode(self.mode_expose)

    @property
    def speed(self) -> float | None:
        return as_float(self._raw(key_of(self.speed_expose)))

    async def on(self, *, confirm: bool = False) -> None:
        await self._set_binary(self.state_expose, on=True, confirm=confirm)

    async def off(self, *, confirm: bool = False) -> None:
        await self._set_binary(self.state_expose, on=False, confirm=confirm)

    async def set_mode(self, mode: str, *, confirm: bool = False) -> None:
        await self._write(self.mode_expose, mode, confirm=confirm)

    async def set_speed(self, speed: float, *, confirm: bool = False) -> None:
        await self._write(self.speed_expose, speed, confirm=confirm)


class LockState(BaseModel):
    model_config = ConfigDict(frozen=True)

    is_locked: bool | None = None
    lock_state: str | None = None


class Lock(_EndpointControl):
    type: Literal[CapabilityType.LOCK] = CapabilityType.LOCK
    state_expose: BinaryExpose | None = None
    lock_state_expose: EnumExpose | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return _keys(self.state_expose, self.lock_state_expose)

    @computed_field
    @property
    def value(self) -> LockState:
        return LockState(is_locked=self.is_locked, lock_state=self.lock_state)

    @property
    def is_locked(self) -> bool | None:
        """The binary state only. The separate lock_state can report a partial lock."""
        return self._binary(self.state_expose)

    @property
    def lock_state(self) -> str | None:
        return self._mode(self.lock_state_expose)

    async def lock(self, *, confirm: bool = False) -> None:
        await self._set_binary(self.state_expose, on=True, confirm=confirm)

    async def unlock(self, *, confirm: bool = False) -> None:
        await self._set_binary(self.state_expose, on=False, confirm=confirm)


def _keys(*fields: ControlField | None) -> tuple[str, ...]:
    return tuple(f.key for f in fields if f is not None and f.key is not None)
