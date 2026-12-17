from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, computed_field

from z2mify.capabilities.capability import Capability, CapabilityType
from z2mify.capabilities.values import as_float, is_on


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
        return is_on(self._raw(self.key), self.value_on, self.value_off)


class Occupancy(BinarySensor):
    type: Literal[CapabilityType.OCCUPANCY] = CapabilityType.OCCUPANCY


class Presence(BinarySensor):
    type: Literal[CapabilityType.PRESENCE] = CapabilityType.PRESENCE


class Contact(BinarySensor):
    type: Literal[CapabilityType.CONTACT] = CapabilityType.CONTACT

    @computed_field
    @property
    def value(self) -> bool | None:
        closed = self._raw(self.key)
        return closed if isinstance(closed, bool) else None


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


class PowerReading(BaseModel):
    model_config = ConfigDict(frozen=True)

    power: float | None
    energy: float | None
    voltage: float | None
    current: float | None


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
        return as_float(self._raw(self.power_key))

    @property
    def energy(self) -> float | None:
        return as_float(self._raw(self.energy_key))

    @property
    def voltage(self) -> float | None:
        return as_float(self._raw(self.voltage_key))

    @property
    def current(self) -> float | None:
        return as_float(self._raw(self.current_key))
