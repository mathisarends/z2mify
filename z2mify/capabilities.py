"""Typed capabilities, built from what a device exposes.

A device is the sum of its capabilities: an Aqara climate sensor is
`Temperature + Humidity + Pressure + Battery + LinkQuality`. Every capability
reads its value from the shared live state, so reads never touch the network.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PrivateAttr,
    computed_field,
)

from z2mify.errors import CapabilityNotWritable
from z2mify.exposes import (
    Access,
    BinaryExpose,
    CompositeExpose,
    EnumExpose,
    Expose,
    ExposedFeature,
    ExposeType,
    LightExpose,
    NumericExpose,
    SpecificExpose,
    SwitchExpose,
    keyed,
)
from z2mify.features import Feature
from z2mify.live import Expectation, LiveEntity, expect_value

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
# Z2M reports brightness and mireds as the device rounds them.
_ROUNDING_TOLERANCE = 2
_XY_TOLERANCE = 0.0002


class CapabilityType(StrEnum):
    """What a capability is; also its attribute name on `Device`."""

    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    PRESSURE = "pressure"
    CO2 = "co2"
    VOC = "voc"
    VOC_INDEX = "voc_index"
    PM25 = "pm25"
    PM10 = "pm10"
    SOIL_MOISTURE = "soil_moisture"
    WATER_LEAK = "water_leak"
    SMOKE = "smoke"
    CARBON_MONOXIDE = "carbon_monoxide"
    GAS = "gas"
    BATTERY_LOW = "battery_low"
    TAMPER = "tamper"
    ILLUMINANCE = "illuminance"
    BATTERY = "battery"
    LINK_QUALITY = "link_quality"
    OCCUPANCY = "occupancy"
    PRESENCE = "presence"
    CONTACT = "contact"
    SWITCH = "switch"
    LIGHT = "light"
    CLIMATE = "climate"
    COVER = "cover"
    FAN = "fan"
    LOCK = "lock"
    POWER_METER = "power_meter"
    RAW = "raw"


class ColorMode(StrEnum):
    """A colour space a light accepts, from its `color_xy` / `color_hs` expose."""

    XY = "xy"
    HS = "hs"


class Capability(BaseModel):
    """Base class of every capability.

    `type` is the snake_case attribute the capability is reachable under on a
    device; `name` adds the endpoint for multi-endpoint devices (`switch_l1`).
    """

    model_config = ConfigDict(frozen=True)

    type: CapabilityType

    endpoint: str | None = None
    access: Access = Access.PUBLISHED

    _live: LiveEntity = PrivateAttr(default_factory=lambda: LiveEntity(""))

    @property
    def name(self) -> str:
        if self.endpoint is None:
            return str(self.type)
        return f"{self.type}_{self.endpoint}"

    @property
    def keys(self) -> tuple[str, ...]:
        """The state payload keys this capability reads."""
        raise NotImplementedError

    @computed_field
    @property
    def value(self) -> Any:
        raise NotImplementedError

    @computed_field
    @property
    def updated_at(self) -> datetime | None:
        stamps = [
            self._live.updated_at[k] for k in self.keys if k in self._live.updated_at
        ]
        return max(stamps, default=None)

    def bound(self, live: LiveEntity) -> Self:
        self._live = live
        return self

    def _raw(self, key: str | None) -> Any:
        return None if key is None else self._live.values.get(key)

    def _require_writable(self, key: str | None, access: Access) -> str:
        if key is None or Access.SETTABLE not in access:
            raise CapabilityNotWritable(f"{self.name} is read-only")
        return key


class NumericSensor(Capability):
    key: str
    unit: str | None = None
    value_min: float | None = None
    value_max: float | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key,)

    @computed_field
    @property
    def value(self) -> float | None:
        raw = self._raw(self.key)
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            return None
        return float(raw)


class Temperature(NumericSensor):
    type: Literal[CapabilityType.TEMPERATURE] = CapabilityType.TEMPERATURE


class Humidity(NumericSensor):
    type: Literal[CapabilityType.HUMIDITY] = CapabilityType.HUMIDITY


class Pressure(NumericSensor):
    type: Literal[CapabilityType.PRESSURE] = CapabilityType.PRESSURE


class CO2(NumericSensor):
    type: Literal[CapabilityType.CO2] = CapabilityType.CO2


class VOC(NumericSensor):
    type: Literal[CapabilityType.VOC] = CapabilityType.VOC


class VOCIndex(NumericSensor):
    type: Literal[CapabilityType.VOC_INDEX] = CapabilityType.VOC_INDEX


class PM25(NumericSensor):
    type: Literal[CapabilityType.PM25] = CapabilityType.PM25


class PM10(NumericSensor):
    type: Literal[CapabilityType.PM10] = CapabilityType.PM10


class SoilMoisture(NumericSensor):
    type: Literal[CapabilityType.SOIL_MOISTURE] = CapabilityType.SOIL_MOISTURE


class Illuminance(NumericSensor):
    type: Literal[CapabilityType.ILLUMINANCE] = CapabilityType.ILLUMINANCE


class _IntegerSensor(NumericSensor):
    @computed_field
    @property
    def value(self) -> int | None:
        raw = self._raw(self.key)
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            return None
        return round(raw)


class Battery(_IntegerSensor):
    type: Literal[CapabilityType.BATTERY] = CapabilityType.BATTERY


class LinkQuality(_IntegerSensor):
    type: Literal[CapabilityType.LINK_QUALITY] = CapabilityType.LINK_QUALITY


class BinarySensor(Capability):
    key: str
    value_on: JsonValue = True
    value_off: JsonValue = False

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key,)

    @computed_field
    @property
    def value(self) -> bool | None:
        return _is_on(self._raw(self.key), self.value_on, self.value_off)


class Occupancy(BinarySensor):
    """Motion, typically from a PIR sensor: `True` after movement, until a timeout."""

    type: Literal[CapabilityType.OCCUPANCY] = CapabilityType.OCCUPANCY


class Presence(BinarySensor):
    """Someone is there, from a mmWave radar that also sees people who sit still."""

    type: Literal[CapabilityType.PRESENCE] = CapabilityType.PRESENCE


class Contact(BinarySensor):
    """`True` means closed, following Zigbee2MQTT."""

    type: Literal[CapabilityType.CONTACT] = CapabilityType.CONTACT

    @computed_field
    @property
    def value(self) -> bool | None:
        # Zigbee2MQTT declares `contact` with value_on=false ("on" is the
        # open/alarm state), so the raw boolean already means "closed".
        raw = self._raw(self.key)
        return raw if isinstance(raw, bool) else None


class WaterLeak(BinarySensor):
    type: Literal[CapabilityType.WATER_LEAK] = CapabilityType.WATER_LEAK


class Smoke(BinarySensor):
    type: Literal[CapabilityType.SMOKE] = CapabilityType.SMOKE


class CarbonMonoxide(BinarySensor):
    type: Literal[CapabilityType.CARBON_MONOXIDE] = CapabilityType.CARBON_MONOXIDE


class Gas(BinarySensor):
    type: Literal[CapabilityType.GAS] = CapabilityType.GAS


class BatteryLow(BinarySensor):
    type: Literal[CapabilityType.BATTERY_LOW] = CapabilityType.BATTERY_LOW


class Tamper(BinarySensor):
    type: Literal[CapabilityType.TAMPER] = CapabilityType.TAMPER


class Switch(Capability):
    type: Literal[CapabilityType.SWITCH] = CapabilityType.SWITCH

    key: str
    value_on: JsonValue = "ON"
    value_off: JsonValue = "OFF"
    value_toggle: JsonValue = None

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key,)

    @computed_field
    @property
    def value(self) -> bool | None:
        return _is_on(self._raw(self.key), self.value_on, self.value_off)

    @property
    def is_on(self) -> bool | None:
        return self.value

    async def on(self, *, confirm: bool = False) -> None:
        await self._send(self.value_on, confirm=confirm)

    async def off(self, *, confirm: bool = False) -> None:
        await self._send(self.value_off, confirm=confirm)

    async def toggle(self, *, confirm: bool = False) -> None:
        if self.value_toggle is not None and not confirm:
            await self._send(self.value_toggle, confirm=False)
            return
        await self._send(
            self.value_off if self.is_on else self.value_on, confirm=confirm
        )

    async def _send(self, wanted: JsonValue, *, confirm: bool) -> None:
        key = self._require_writable(self.key, self.access)
        await self._live.send(
            {key: wanted}, expect={key: expect_value(wanted)}, confirm=confirm
        )


class LightState(BaseModel):
    """A light's state in friendly units."""

    model_config = ConfigDict(frozen=True)

    is_on: bool | None
    brightness: float | None
    """0.0-1.0"""
    color_temp: int | None
    """Kelvin"""
    color: dict[str, JsonValue] | None


class Light(Capability):
    """A light. Brightness is 0.0-1.0 and colour temperature is in Kelvin.

    Ranges are kept in Zigbee2MQTT's units: `brightness_range` in device
    steps (usually `(0, 254)`) and `color_temp_range` in mireds.
    """

    type: Literal[CapabilityType.LIGHT] = CapabilityType.LIGHT

    state_key: str
    value_on: JsonValue = "ON"
    value_off: JsonValue = "OFF"
    brightness_key: str | None = None
    brightness_range: tuple[int, int] | None = None
    color_temp_key: str | None = None
    color_temp_range: tuple[int, int] | None = None
    color_key: str | None = None
    color_modes: tuple[ColorMode, ...] = ()

    @property
    def keys(self) -> tuple[str, ...]:
        keys = (
            self.state_key,
            self.brightness_key,
            self.color_temp_key,
            self.color_key,
        )
        return tuple(k for k in keys if k is not None)

    @computed_field
    @property
    def value(self) -> LightState:
        color = self._raw(self.color_key)
        return LightState(
            is_on=self.is_on,
            brightness=self.brightness,
            color_temp=self.color_temp,
            color=color if isinstance(color, dict) else None,
        )

    @property
    def is_on(self) -> bool | None:
        return _is_on(self._raw(self.state_key), self.value_on, self.value_off)

    @property
    def brightness(self) -> float | None:
        raw = self._raw(self.brightness_key)
        if not _is_number(raw) or self.brightness_range is None:
            return None
        low, high = self.brightness_range
        return round((raw - low) / (high - low), 4) if high > low else None

    @property
    def color_temp(self) -> int | None:
        raw = self._raw(self.color_temp_key)
        return round(1_000_000 / raw) if _is_number(raw) and raw > 0 else None

    @property
    def kelvin_range(self) -> tuple[int, int] | None:
        if self.color_temp_range is None:
            return None
        low, high = self.color_temp_range
        return round(1_000_000 / high), round(1_000_000 / max(low, 1))

    async def turn_on(
        self,
        *,
        brightness: float | None = None,
        color_temp: int | None = None,
        color: str | tuple[float, float] | None = None,
        transition: float | None = None,
        confirm: bool = False,
    ) -> None:
        """Turn the light on.

        `brightness` is 0.0-1.0, `color_temp` is Kelvin, `color` is `"#rrggbb"`
        or a CIE `(x, y)` pair and `transition` is in seconds.
        """
        state_key = self._require_writable(self.state_key, self.access)
        payload: dict[str, JsonValue] = {state_key: self.value_on}
        expect: dict[str, Expectation] = {state_key: expect_value(self.value_on)}
        if brightness is not None:
            key, raw = self._brightness_payload(brightness)
            payload[key] = raw
            expect[key] = _near(raw)
        if color_temp is not None:
            key, mired = self._color_temp_payload(color_temp)
            payload[key] = mired
            expect[key] = _near(mired)
        if color is not None:
            key, value = self._color_payload(color)
            payload[key] = value
            expect[key] = _expect_color(color)
        _add_transition(payload, transition)
        await self._live.send(payload, expect=expect, confirm=confirm)

    async def turn_off(
        self, *, transition: float | None = None, confirm: bool = False
    ) -> None:
        state_key = self._require_writable(self.state_key, self.access)
        payload: dict[str, JsonValue] = {state_key: self.value_off}
        _add_transition(payload, transition)
        await self._live.send(
            payload, expect={state_key: expect_value(self.value_off)}, confirm=confirm
        )

    async def toggle(
        self, *, transition: float | None = None, confirm: bool = False
    ) -> None:
        if self.is_on:
            await self.turn_off(transition=transition, confirm=confirm)
        else:
            await self.turn_on(transition=transition, confirm=confirm)

    def _brightness_payload(self, brightness: float) -> tuple[str, int]:
        if self.brightness_key is None or self.brightness_range is None:
            raise ValueError(f"{self.name} has no adjustable brightness")
        if not 0.0 <= brightness <= 1.0:
            raise ValueError(f"brightness must be within [0.0, 1.0], got {brightness}")
        low, high = self.brightness_range
        return self.brightness_key, round(low + brightness * (high - low))

    def _color_temp_payload(self, kelvin: int) -> tuple[str, int]:
        if self.color_temp_key is None:
            raise ValueError(f"{self.name} has no adjustable colour temperature")
        if kelvin <= 0:
            raise ValueError(f"color_temp must be positive Kelvin, got {kelvin}")
        mired = round(1_000_000 / kelvin)
        if self.color_temp_range is not None:
            low, high = self.color_temp_range
            if not low <= mired <= high:
                raise ValueError(
                    f"color_temp must be within {self.kelvin_range} K, got {kelvin} K"
                )
        return self.color_temp_key, mired

    def _color_payload(self, color: str | tuple[float, float]) -> tuple[str, JsonValue]:
        if self.color_key is None:
            raise ValueError(f"{self.name} has no adjustable colour")
        if isinstance(color, str):
            if not _HEX_COLOR.fullmatch(color):
                raise ValueError(f"color must look like '#rrggbb', got {color!r}")
            return self.color_key, {"hex": color}
        x, y = color
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"CIE x/y must be within [0.0, 1.0], got {color}")
        return self.color_key, {"x": x, "y": y}


type _ControlField = BinaryExpose | NumericExpose | EnumExpose


class _EndpointControl(Capability):
    def _mode(self, expose: EnumExpose | None) -> str | None:
        raw = self._raw(_key_of(expose))
        return raw if isinstance(raw, str) else None

    def _binary(self, expose: BinaryExpose | None) -> bool | None:
        if expose is None:
            return None
        return _is_on(self._raw(expose.key), expose.value_on, expose.value_off)

    async def _set_binary(
        self, expose: BinaryExpose | None, *, on: bool, confirm: bool
    ) -> None:
        if expose is None:
            raise CapabilityNotWritable(f"{self.name} has no binary control")
        value = expose.value_on if on else expose.value_off
        await self._write(expose, value, confirm=confirm)

    async def _write(
        self, expose: _ControlField | None, value: JsonValue, *, confirm: bool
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
        return _float(self._raw(_key_of(self.local_sensor)))

    @property
    def target_temperature(self) -> float | None:
        return _float(self._raw(_key_of(self.heating_setpoint)))

    @property
    def cooling_temperature(self) -> float | None:
        return _float(self._raw(_key_of(self.cooling_setpoint)))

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
        return _float(self._raw(_key_of(self.position_expose)))

    @property
    def tilt(self) -> float | None:
        return _float(self._raw(_key_of(self.tilt_expose)))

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
        return _float(self._raw(_key_of(self.speed_expose)))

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


class PowerReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    power: float | None
    """W"""
    energy: float | None
    """kWh"""
    voltage: float | None
    """V"""
    current: float | None
    """A"""


class PowerMeter(Capability):
    type: Literal[CapabilityType.POWER_METER] = CapabilityType.POWER_METER

    power_key: str | None = None
    energy_key: str | None = None
    voltage_key: str | None = None
    current_key: str | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        keys = (self.power_key, self.energy_key, self.voltage_key, self.current_key)
        return tuple(k for k in keys if k is not None)

    @computed_field
    @property
    def value(self) -> PowerReading:
        return PowerReading(
            power=self.power,
            energy=self.energy,
            voltage=self.voltage,
            current=self.current,
        )

    @property
    def power(self) -> float | None:
        return _float(self._raw(self.power_key))

    @property
    def energy(self) -> float | None:
        return _float(self._raw(self.energy_key))

    @property
    def voltage(self) -> float | None:
        return _float(self._raw(self.voltage_key))

    @property
    def current(self) -> float | None:
        return _float(self._raw(self.current_key))


class RawFeature(Capability):
    """An expose z2mify has no typed capability for, preserved as-is."""

    type: Literal[CapabilityType.RAW] = CapabilityType.RAW

    feature: str
    expose_type: Annotated[ExposeType | str, Field(union_mode="left_to_right")]
    key: str | None = None
    unit: str | None = None

    @property
    def name(self) -> str:
        return self.key or self.feature

    @property
    def keys(self) -> tuple[str, ...]:
        return () if self.key is None else (self.key,)

    @computed_field
    @property
    def value(self) -> JsonValue:
        value: JsonValue = self._raw(self.key)
        return value


type _NumericSensors = (
    Temperature
    | Humidity
    | Pressure
    | Illuminance
    | Battery
    | LinkQuality
    | CO2
    | VOC
    | VOCIndex
    | PM25
    | PM10
    | SoilMoisture
)
type _BinarySensors = (
    Occupancy
    | Presence
    | Contact
    | WaterLeak
    | Smoke
    | CarbonMonoxide
    | Gas
    | BatteryLow
    | Tamper
)


type AnyCapability = Annotated[
    _NumericSensors
    | _BinarySensors
    | Switch
    | Light
    | Climate
    | Cover
    | Fan
    | Lock
    | PowerMeter
    | RawFeature,
    Field(discriminator="type"),
]
"""Any concrete capability, discriminated on its `type`."""


def build_capabilities(
    exposes: Iterable[Expose],
) -> tuple[list[AnyCapability], list[RawFeature]]:
    """Map a device's exposes to typed capabilities and raw features."""
    builder = _Builder()
    for expose in exposes:
        builder.add(expose)
    return builder.finish()


def shared_controls(members: Sequence[Sequence[Capability]]) -> list[AnyCapability]:
    """Controls every group member supports, addressed with plain group keys."""
    if not members:
        return []
    shared: list[AnyCapability] = []
    switches = [find_default(caps, Switch) for caps in members]
    if all(s is not None and Access.SETTABLE in s.access for s in switches):
        shared.append(Switch(key="state", access=Access.PUBLISHED | Access.SETTABLE))
    lights = [find_default(caps, Light) for caps in members]
    present = [light for light in lights if light is not None]
    if len(present) == len(lights):
        shared.append(_shared_light(present))
    return shared


def find_default[C: Capability](
    capabilities: Iterable[Capability], kind: type[C]
) -> C | None:
    """The endpoint-less instance of `kind`, or the only one there is."""
    found = [c for c in capabilities if isinstance(c, kind)]
    for capability in found:
        if capability.endpoint is None:
            return capability
    return found[0] if len(found) == 1 else None


def _shared_light(lights: Sequence[Light]) -> Light:
    def common_range(ranges: list[tuple[int, int] | None]) -> tuple[int, int] | None:
        if any(r is None for r in ranges):
            return None
        bounds = [r for r in ranges if r is not None]
        return max(r[0] for r in bounds), min(r[1] for r in bounds)

    brightness = common_range([light.brightness_range for light in lights])
    color_temp = common_range([light.color_temp_range for light in lights])
    modes = set(lights[0].color_modes).intersection(
        *(light.color_modes for light in lights)
    )
    return Light(
        state_key="state",
        access=Access.PUBLISHED | Access.SETTABLE,
        brightness_key="brightness" if brightness else None,
        brightness_range=brightness,
        color_temp_key="color_temp" if color_temp else None,
        color_temp_range=color_temp,
        color_key="color" if modes else None,
        color_modes=tuple(sorted(modes)),
    )


_NUMERIC_SENSORS: Mapping[str, type[_NumericSensors]] = {
    "co2": CO2,
    "voc": VOC,
    "voc_index": VOCIndex,
    "pm25": PM25,
    "pm10": PM10,
    "soil_moisture": SoilMoisture,
    "temperature": Temperature,
    "humidity": Humidity,
    "pressure": Pressure,
    "battery": Battery,
    "linkquality": LinkQuality,
}
_BINARY_SENSORS: Mapping[str, type[_BinarySensors]] = {
    "water_leak": WaterLeak,
    "smoke": Smoke,
    "carbon_monoxide": CarbonMonoxide,
    "gas": Gas,
    "battery_low": BatteryLow,
    "tamper": Tamper,
    "occupancy": Occupancy,
    "presence": Presence,
    "contact": Contact,
}
_POWER_FEATURES = ("power", "energy", "voltage", "current")
_COLOR_MODES: Mapping[str, ColorMode] = {
    "color_xy": ColorMode.XY,
    "color_hs": ColorMode.HS,
}


class _Builder:
    def __init__(self) -> None:
        self.capabilities: list[AnyCapability] = []
        self.raw: list[RawFeature] = []
        self.illuminance: dict[str | None, dict[str, NumericExpose]] = {}
        self.power: dict[str | None, dict[str, NumericExpose]] = {}
        self._controls: dict[tuple[ExposeType, str | None], list[_ControlField]] = {}

    def add(self, expose: Expose) -> None:
        match expose:
            case LightExpose():
                self._add_light(expose)
            case SwitchExpose():
                self._add_switch(expose)
            case SpecificExpose():
                self._add_control(expose)
            case NumericExpose(key=str(), name=str(name)) if name in _NUMERIC_SENSORS:
                kind = _NUMERIC_SENSORS[name]
                self.capabilities.append(_numeric(kind, expose, expose.endpoint))
            case NumericExpose(
                key=str(), name="illuminance" | "illuminance_lux" as name
            ):
                self.illuminance.setdefault(expose.endpoint, {})[name] = expose
            case NumericExpose(key=str(), name=str(name)) if name in _POWER_FEATURES:
                self.power.setdefault(expose.endpoint, {})[name] = expose
            case BinaryExpose(key=str(key), name=str(name)) if name in _BINARY_SENSORS:
                self.capabilities.append(
                    _BINARY_SENSORS[name](
                        key=key,
                        endpoint=expose.endpoint,
                        access=expose.access,
                        value_on=expose.value_on,
                        value_off=expose.value_off,
                    )
                )
            case _:
                self._add_raw(expose)

    def finish(self) -> tuple[list[AnyCapability], list[RawFeature]]:
        for (kind, endpoint), features in self._controls.items():
            control = _control(kind, endpoint, features)
            keys = control.keys
            if keys:
                access = _union_access(f for f in features if f.key in keys)
                self.capabilities.append(control.model_copy(update={"access": access}))
        for endpoint, found in self.illuminance.items():
            # Before Zigbee2MQTT 2.0 `illuminance` was a raw sensor value and
            # `illuminance_lux` the lux reading; since 2.0 `illuminance` is lux.
            lux = found.get("illuminance_lux") or found["illuminance"]
            self.capabilities.append(_numeric(Illuminance, lux, endpoint))
            if "illuminance_lux" in found and "illuminance" in found:
                self.raw.append(_raw_feature(found["illuminance"]))
        for endpoint, found in self.power.items():
            if "power" not in found and "energy" not in found:
                # A battery sensor's `voltage` is not a power meter.
                self.raw.extend(_raw_feature(e) for e in found.values())
                continue
            self.capabilities.append(
                PowerMeter(
                    endpoint=endpoint,
                    access=_union_access(found.values()),
                    power_key=_key_of(found.get("power")),
                    energy_key=_key_of(found.get("energy")),
                    voltage_key=_key_of(found.get("voltage")),
                    current_key=_key_of(found.get("current")),
                )
            )
        return self.capabilities, self.raw

    def _add_control(self, expose: SpecificExpose) -> None:
        for feature in keyed(expose):
            # Keep existing RawFeature subscriptions for individual properties.
            self.raw.append(_raw_feature(feature))
            if isinstance(feature, BinaryExpose | NumericExpose | EnumExpose):
                group = (expose.type, feature.endpoint)
                self._controls.setdefault(group, []).append(feature)

    def _add_switch(self, expose: SwitchExpose) -> None:
        for feature in expose.features:
            match feature:
                case BinaryExpose(name="state", key=str(key)):
                    self.capabilities.append(
                        Switch(
                            key=key,
                            endpoint=feature.endpoint or expose.endpoint,
                            access=feature.access,
                            value_on=feature.value_on,
                            value_off=feature.value_off,
                            value_toggle=feature.value_toggle,
                        )
                    )
                case _:
                    self._add_raw(feature)

    def _add_light(self, expose: LightExpose) -> None:
        state: BinaryExpose | None = None
        brightness: NumericExpose | None = None
        color_temp: NumericExpose | None = None
        colors: list[tuple[CompositeExpose, ColorMode]] = []
        others: list[Expose] = []
        for feature in expose.features:
            match feature:
                case BinaryExpose(name="state", key=str()):
                    state = feature
                case NumericExpose(name="brightness"):
                    brightness = feature
                case NumericExpose(name="color_temp"):
                    color_temp = feature
                case CompositeExpose(name=str(name)) if name in _COLOR_MODES:
                    colors.append((feature, _COLOR_MODES[name]))
                case _:
                    others.append(feature)
        if state is None or state.key is None:
            self._add_raw(expose)
            return
        self.capabilities.append(
            Light(
                endpoint=state.endpoint or expose.endpoint,
                access=state.access,
                state_key=state.key,
                value_on=state.value_on,
                value_off=state.value_off,
                brightness_key=_key_of(brightness),
                brightness_range=_int_range(brightness, default=(0, 254)),
                color_temp_key=_key_of(color_temp),
                color_temp_range=_int_range(color_temp, default=None),
                color_key=colors[0][0].key if colors else None,
                color_modes=tuple(mode for _, mode in colors),
            )
        )
        for feature in others:
            self._add_raw(feature)

    def _add_raw(self, expose: Expose) -> None:
        self.raw.extend(_raw_feature(e) for e in keyed(expose))


def _control(
    kind: ExposeType, endpoint: str | None, features: Sequence[_ControlField]
) -> Climate | Cover | Fan | Lock:
    numbers = {e.name: e for e in features if isinstance(e, NumericExpose)}
    modes = {e.name: e for e in features if isinstance(e, EnumExpose)}
    states = {e.name: e for e in features if isinstance(e, BinaryExpose)}
    match kind:
        case ExposeType.COVER:
            return Cover(
                endpoint=endpoint,
                state_expose=modes.get("state") or states.get("state"),
                position_expose=numbers.get("position"),
                tilt_expose=numbers.get("tilt"),
            )
        case ExposeType.FAN:
            return Fan(
                endpoint=endpoint,
                state_expose=states.get("state"),
                mode_expose=modes.get("mode") or modes.get("fan_mode"),
                speed_expose=numbers.get("speed"),
            )
        case ExposeType.LOCK:
            return Lock(
                endpoint=endpoint,
                state_expose=states.get("state"),
                lock_state_expose=modes.get("lock_state"),
            )
    return Climate(
        endpoint=endpoint,
        local_sensor=numbers.get("local_temperature"),
        heating_setpoint=numbers.get("occupied_heating_setpoint")
        or numbers.get("current_heating_setpoint"),
        cooling_setpoint=numbers.get("occupied_cooling_setpoint"),
        mode_expose=modes.get("system_mode"),
        running_state_expose=modes.get("running_state"),
        preset_expose=modes.get("preset"),
        fan_mode_expose=modes.get("fan_mode"),
    )


def _numeric(
    kind: type[_NumericSensors], expose: NumericExpose, endpoint: str | None
) -> _NumericSensors:
    assert expose.key is not None
    return kind(
        key=expose.key,
        endpoint=endpoint,
        access=expose.access,
        unit=expose.unit,
        value_min=expose.value_min,
        value_max=expose.value_max,
    )


def _raw_feature(expose: Expose) -> RawFeature:
    return RawFeature(
        feature=expose.name or expose.key or expose.type,
        expose_type=expose.type,
        key=expose.key,
        endpoint=expose.endpoint,
        access=expose.access,
        unit=expose.unit if isinstance(expose, NumericExpose) else None,
    )


def _int_range(
    expose: NumericExpose | None, *, default: tuple[int, int] | None
) -> tuple[int, int] | None:
    match expose:
        case None:
            return None
        case NumericExpose(value_min=float(low), value_max=float(high)):
            return round(low), round(high)
        case _:
            return default


def _key_of(expose: ExposedFeature | None) -> str | None:
    return None if expose is None else expose.key


def _keys(*fields: _ControlField | None) -> tuple[str, ...]:
    return tuple(f.key for f in fields if f is not None and f.key is not None)


def _union_access(exposes: Iterable[ExposedFeature]) -> Access:
    access = Access(0)
    for expose in exposes:
        access |= expose.access
    return access


def _is_on(raw: object, value_on: JsonValue, value_off: JsonValue) -> bool | None:
    # JSON true and 1 compare equal in Python but are distinct Zigbee values.
    if raw is None:
        return None
    if raw == value_on and isinstance(raw, bool) == isinstance(value_on, bool):
        return True
    if raw == value_off and isinstance(raw, bool) == isinstance(value_off, bool):
        return False
    return None


def _is_number(raw: object) -> bool:
    return isinstance(raw, int | float) and not isinstance(raw, bool)


def _float(raw: object) -> float | None:
    return (
        float(raw)
        if isinstance(raw, int | float) and not isinstance(raw, bool)
        else None
    )


def _near(wanted: int) -> Expectation:
    return lambda actual: (
        _is_number(actual) and abs(actual - wanted) <= _ROUNDING_TOLERANCE
    )


def _expect_color(color: str | tuple[float, float]) -> Expectation:
    x, y = _hex_to_xy(color) if isinstance(color, str) else color

    def matches(actual: object) -> bool:
        match actual:
            case {"x": int() | float() as actual_x, "y": int() | float() as actual_y}:
                return (
                    _is_number(actual_x)
                    and _is_number(actual_y)
                    and abs(actual_x - x) <= _XY_TOLERANCE
                    and abs(actual_y - y) <= _XY_TOLERANCE
                )
            case {"hex": str(reported)} if isinstance(color, str):
                return reported.lower() == color.lower()
            case _:
                return False

    return matches


def _hex_to_xy(color: str) -> tuple[float, float]:
    def linear(channel: int) -> float:
        value = channel / 255
        return ((value + 0.055) / 1.055) ** 2.4 if value > 0.04045 else value / 12.92

    red, green, blue = map(linear, bytes.fromhex(color[1:]))
    # Match Zigbee2MQTT's Wide RGB D65 conversion for hex commands.
    x = 0.664511 * red + 0.154324 * green + 0.162028 * blue
    y = 0.283881 * red + 0.668433 * green + 0.047685 * blue
    z = 0.000088 * red + 0.072310 * green + 0.986039 * blue
    total = x + y + z
    return (x / total, y / total) if total else (0.0, 0.0)


def _add_transition(payload: dict[str, JsonValue], transition: float | None) -> None:
    if transition is None:
        return
    if transition < 0:
        raise ValueError(f"transition must not be negative, got {transition}")
    payload["transition"] = transition
