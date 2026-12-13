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
from z2mify.exposes import Access, ExposeType
from z2mify.live import LiveEntity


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
