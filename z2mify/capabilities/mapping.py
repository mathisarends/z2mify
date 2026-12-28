from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated

from pydantic import BaseModel, Field, JsonValue

from z2mify.capabilities.capability import Capability, RawFeature
from z2mify.capabilities.controls import (
    Climate,
    ClimateState,
    ControlField,
    Cover,
    CoverState,
    Fan,
    FanState,
    Lock,
    LockState,
)
from z2mify.capabilities.lights import ColorMode, Light, LightState, ValueRange
from z2mify.capabilities.sensors import (
    CO2,
    PM10,
    PM25,
    VOC,
    Battery,
    BatteryLow,
    CarbonMonoxide,
    Contact,
    Gas,
    Humidity,
    Illuminance,
    LinkQuality,
    Occupancy,
    PowerMeter,
    PowerReading,
    Presence,
    Pressure,
    Smoke,
    SoilMoisture,
    Tamper,
    Temperature,
    VOCIndex,
    WaterLeak,
)
from z2mify.capabilities.switches import Switch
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
    key_of,
    keyed,
)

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
type AnyReading = (
    JsonValue
    | ClimateState
    | CoverState
    | FanState
    | LightState
    | LockState
    | PowerReading
)


def build_capabilities(
    exposes: Iterable[Expose],
) -> tuple[list[AnyCapability], list[RawFeature]]:
    builder = _Builder()
    for expose in exposes:
        builder.add(expose)
    return builder.finish()


def shared_controls(members: Sequence[Sequence[Capability]]) -> list[AnyCapability]:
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
    found = [c for c in capabilities if isinstance(c, kind)]
    for capability in found:
        if capability.endpoint is None:
            return capability
    return found[0] if len(found) == 1 else None


def _shared_light(lights: Sequence[Light]) -> Light:
    # smelt: ignore-next[layout/misplaced-local-helper] -- The module is at its limit of 12 private definitions.
    def common_range(ranges: list[ValueRange | None]) -> ValueRange | None:
        if any(r is None for r in ranges):
            return None
        bounds = [r for r in ranges if r is not None]
        low = max(r.low for r in bounds)
        high = min(r.high for r in bounds)
        return ValueRange(low, high)

    brightness_ranges = [light.brightness_range for light in lights]
    color_temp_ranges = [light.color_temp_range for light in lights]
    brightness = common_range(brightness_ranges)
    color_temp = common_range(color_temp_ranges)
    color_modes = [light.color_modes for light in lights]
    modes = set(color_modes[0]).intersection(*color_modes)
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
_COLOR_MODES: Mapping[str, ColorMode] = {
    "color_xy": ColorMode.XY,
    "color_hs": ColorMode.HS,
}


class _PowerFeatures(BaseModel, frozen=True):
    power: NumericExpose | None = None
    energy: NumericExpose | None = None
    voltage: NumericExpose | None = None
    current: NumericExpose | None = None


class _NumericControls(BaseModel, frozen=True):
    position: NumericExpose | None = None
    tilt: NumericExpose | None = None
    speed: NumericExpose | None = None
    local_temperature: NumericExpose | None = None
    occupied_heating_setpoint: NumericExpose | None = None
    current_heating_setpoint: NumericExpose | None = None
    occupied_cooling_setpoint: NumericExpose | None = None


class _ModeControls(BaseModel, frozen=True):
    state: EnumExpose | None = None
    mode: EnumExpose | None = None
    fan_mode: EnumExpose | None = None
    lock_state: EnumExpose | None = None
    system_mode: EnumExpose | None = None
    running_state: EnumExpose | None = None
    preset: EnumExpose | None = None


class _Builder:
    def __init__(self) -> None:
        self.capabilities: list[AnyCapability] = []
        self.raw: list[RawFeature] = []
        self.illuminance: dict[str | None, dict[str, NumericExpose]] = {}
        self.power: dict[str | None, dict[str, NumericExpose]] = {}
        self._controls: dict[tuple[ExposeType, str | None], list[ControlField]] = {}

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
            case NumericExpose(key=str(), name=str(name)) if (
                name in _PowerFeatures.model_fields
            ):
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
            lux_before_z2m_2_0 = found.get("illuminance_lux")
            lux = lux_before_z2m_2_0 or found["illuminance"]
            self.capabilities.append(_numeric(Illuminance, lux, endpoint))
            if lux_before_z2m_2_0 is not None and "illuminance" in found:
                self.raw.append(_raw_feature(found["illuminance"]))
        for endpoint, found in self.power.items():
            meter = _PowerFeatures.model_validate(found)
            if meter.power is None and meter.energy is None:
                self.raw.extend(_raw_feature(e) for e in found.values())
                continue
            self.capabilities.append(
                PowerMeter(
                    endpoint=endpoint,
                    access=_union_access(found.values()),
                    power_key=key_of(meter.power),
                    energy_key=key_of(meter.energy),
                    voltage_key=key_of(meter.voltage),
                    current_key=key_of(meter.current),
                )
            )
        return self.capabilities, self.raw

    def _add_control(self, expose: SpecificExpose) -> None:
        for feature in keyed(expose):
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
                brightness_key=key_of(brightness),
                brightness_range=_int_range(brightness, default=ValueRange(0, 254)),
                color_temp_key=key_of(color_temp),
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
    kind: ExposeType, endpoint: str | None, features: Sequence[ControlField]
) -> Climate | Cover | Fan | Lock:
    numeric: dict[str, NumericExpose] = {}
    enumerated: dict[str, EnumExpose] = {}
    state: BinaryExpose | None = None
    for feature in features:
        match feature:
            case NumericExpose(name=str(name)):
                numeric[name] = feature
            case EnumExpose(name=str(name)):
                enumerated[name] = feature
            case BinaryExpose(name="state"):
                state = feature
    numbers = _NumericControls.model_validate(numeric)
    modes = _ModeControls.model_validate(enumerated)
    match kind:
        case ExposeType.COVER:
            return Cover(
                endpoint=endpoint,
                state_expose=modes.state or state,
                position_expose=numbers.position,
                tilt_expose=numbers.tilt,
            )
        case ExposeType.FAN:
            return Fan(
                endpoint=endpoint,
                state_expose=state,
                mode_expose=modes.mode or modes.fan_mode,
                speed_expose=numbers.speed,
            )
        case ExposeType.LOCK:
            return Lock(
                endpoint=endpoint,
                state_expose=state,
                lock_state_expose=modes.lock_state,
            )
    return Climate(
        endpoint=endpoint,
        local_sensor=numbers.local_temperature,
        heating_setpoint=numbers.occupied_heating_setpoint
        or numbers.current_heating_setpoint,
        cooling_setpoint=numbers.occupied_cooling_setpoint,
        mode_expose=modes.system_mode,
        running_state_expose=modes.running_state,
        preset_expose=modes.preset,
        fan_mode_expose=modes.fan_mode,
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
    expose: NumericExpose | None, *, default: ValueRange | None
) -> ValueRange | None:
    match expose:
        case None:
            return None
        case NumericExpose(value_min=float(low), value_max=float(high)):
            return ValueRange(round(low), round(high))
        case _:
            return default


def _union_access(exposes: Iterable[ExposedFeature]) -> Access:
    access = Access(0)
    for expose in exposes:
        access |= expose.access
    return access
