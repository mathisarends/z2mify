from __future__ import annotations

from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from datetime import datetime
from enum import StrEnum
from functools import cached_property
from typing import Annotated, Any, overload

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    JsonValue,
    PrivateAttr,
    computed_field,
)

from z2mify.capabilities import (
    CO2,
    PM10,
    PM25,
    VOC,
    AnyCapability,
    Battery,
    BatteryLow,
    Capability,
    CarbonMonoxide,
    Climate,
    Contact,
    Cover,
    Fan,
    Gas,
    Humidity,
    Illuminance,
    Light,
    LinkQuality,
    Lock,
    Occupancy,
    PowerMeter,
    Presence,
    Pressure,
    RawFeature,
    Smoke,
    SoilMoisture,
    Switch,
    Tamper,
    Temperature,
    VOCIndex,
    WaterLeak,
    find_default,
)
from z2mify.errors import CapabilityNotSupported
from z2mify.exposes import Expose, keyed, validate_write
from z2mify.features import Feature
from z2mify.live import LiveEntity, expect_reported


def identifies(identifier: str, device: Device) -> bool:
    """Whether `identifier` is the device's friendly name or IEEE address."""
    return identifier == device.name or normalize_ieee(identifier) == device.ieee


def normalize_ieee(address: str) -> str:
    """Zigbee2MQTT writes IEEE addresses in lower case; labels and apps do not."""
    return address.lower()


type IeeeAddress = Annotated[str, AfterValidator(normalize_ieee)]
"""An IEEE address such as `0x00158d0001abcdef`, compared case-insensitively."""


class DeviceType(StrEnum):
    """A device's role in the Zigbee network, as Zigbee2MQTT names it."""

    COORDINATOR = "Coordinator"
    ROUTER = "Router"
    END_DEVICE = "EndDevice"
    GREEN_POWER = "GreenPower"
    UNKNOWN = "Unknown"

    @classmethod
    def _missing_(cls, value: object) -> DeviceType | None:
        # A role a later Zigbee2MQTT adds must not make the device unparsable.
        return cls.UNKNOWN if isinstance(value, str) else None


class DeviceState(BaseModel):
    """A snapshot of everything known about a device or group right now."""

    model_config = ConfigDict(frozen=True)

    raw: dict[str, JsonValue]
    """The merged state payloads, as Zigbee2MQTT published them."""
    values: dict[str, Any]
    """Capability name to typed value, e.g. `{"temperature": 21.5}`.

    A typed capability wins over a raw feature of the same name.
    """
    updated_at: dict[str, datetime]
    available: bool | None
    last_seen: datetime | None


class _Controllable(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    capabilities: tuple[AnyCapability, ...] = ()

    _live: LiveEntity = PrivateAttr(default_factory=lambda: LiveEntity(""))

    @property
    def state(self) -> DeviceState:
        return DeviceState(
            raw=dict(self._live.values),
            values=self._values(),
            updated_at=dict(self._live.updated_at),
            available=self._live.available,
            last_seen=self._live.last_seen,
        )

    def has(self, kind: type[Capability], endpoint: str | None = None) -> bool:
        return self._find(kind, endpoint) is not None

    def get[C: Capability](self, kind: type[C], endpoint: str | None = None) -> C:
        """The capability of type `kind`.

        Without `endpoint`, returns the endpoint-less instance or the only one.
        """
        found = self._find(kind, endpoint)
        if found is None:
            where = f" on endpoint {endpoint!r}" if endpoint else ""
            raise CapabilityNotSupported(
                f"{self.name!r} has no {kind.__name__}{where}"
                f"{self._endpoint_hint(kind, endpoint)}"
            )
        return found

    def all[C: Capability](self, kind: type[C]) -> dict[str | None, C]:
        """Every instance of `kind`, keyed by endpoint."""
        return {c.endpoint: c for c in self._all_capabilities() if isinstance(c, kind)}

    @property
    def switch(self) -> Switch:
        return self.get(Switch)

    @property
    def switches(self) -> dict[str | None, Switch]:
        return self.all(Switch)

    @property
    def light(self) -> Light:
        return self.get(Light)

    @property
    def lights(self) -> dict[str | None, Light]:
        return self.all(Light)

    async def set(
        self, payload: Mapping[str, JsonValue], *, confirm: bool = False
    ) -> None:
        """Publish a raw payload to `<base>/<name>/set`.

        Keys that match an expose are validated first; other keys are sent
        unchanged. `confirm` waits for the keys the state topic reports, so
        options such as `transition` may come along. Raises `ValueError` when
        every key is write-only.
        """
        for key, value in payload.items():
            expose = self._exposes.get(key)
            if expose is not None:
                validate_write(expose, value)
        keys = [key for key in payload if self._reports(key)]
        if not keys:
            # Devices can report more than they advertise.
            keys = [key for key in payload if key not in self._exposes]
        if confirm and not keys:
            raise ValueError(
                f"{self.name!r} does not report {sorted(payload)} for confirmation"
            )
        expect = {k: expect_reported(payload[k], self._exposes.get(k)) for k in keys}
        await self._live.send(dict(payload), expect=expect, confirm=confirm)

    @cached_property
    def _exposes(self) -> dict[str, Expose]:
        return {}

    def _reports(self, key: str) -> bool:
        expose = self._exposes.get(key)
        if expose is not None:
            return expose.published
        return any(key in c.keys for c in self._all_capabilities())

    def _values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for capability in self._all_capabilities():
            # A raw feature can share its name with a typed capability, e.g.
            # the raw `illuminance` next to `illuminance_lux`; the typed one,
            # which comes first, wins and the raw reading stays in `raw`.
            values.setdefault(capability.name, capability.value)
        return values

    def _all_capabilities(self) -> Iterable[Capability]:
        return self.capabilities

    def _find[C: Capability](self, kind: type[C], endpoint: str | None) -> C | None:
        if endpoint is None:
            return find_default(self._all_capabilities(), kind)
        return self.all(kind).get(endpoint)

    def _endpoint_hint(self, kind: type[Capability], endpoint: str | None) -> str:
        endpoints = [e for e in self.all(kind) if e is not None]
        if endpoint is None and endpoints:
            return f"; it has endpoints {endpoints}, use .all({kind.__name__})"
        return ""


class Device(_Controllable):
    """A Zigbee device as listed in `bridge/devices`.

    The model is a snapshot of the registry entry; `available`, `last_seen`,
    `state` and capability values are live.
    """

    ieee: IeeeAddress
    type: DeviceType
    model: str | None = None
    vendor: str | None = None
    description: str | None = None
    power_source: str | None = None
    room: str | None = None
    supported: bool = True
    interview_completed: bool = True
    disabled: bool = False
    raw_features: tuple[RawFeature, ...] = ()
    exposes: tuple[Expose, ...] = ()

    _endpoint_names: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def features(self) -> dict[str, Feature]:
        """All advertised top-level payload properties, keyed as sent over MQTT."""
        return {key: self.feature(key) for key in self._exposes}

    def has_feature(self, key: str) -> bool:
        return key in self._exposes

    def feature(self, key: str) -> Feature:
        expose = self._exposes.get(key)
        if expose is None:
            raise CapabilityNotSupported(f"{self.name!r} has no property {key!r}")
        feature = Feature(expose=expose)
        return feature.bound(self._live)

    @property
    def is_coordinator(self) -> bool:
        return self.type is DeviceType.COORDINATOR

    @property
    def usable(self) -> bool:
        """Whether capability queries include this device by default."""
        return (
            not self.is_coordinator
            and self.supported
            and self.interview_completed
            and not self.disabled
        )

    @computed_field
    @property
    def available(self) -> bool | None:
        """`None` when Zigbee2MQTT's availability tracking is disabled."""
        return self._live.available

    @computed_field
    @property
    def last_seen(self) -> datetime | None:
        return self._live.last_seen

    @property
    def temperature(self) -> Temperature:
        return self.get(Temperature)

    @property
    def humidity(self) -> Humidity:
        return self.get(Humidity)

    @property
    def pressure(self) -> Pressure:
        return self.get(Pressure)

    @property
    def co2(self) -> CO2:
        return self.get(CO2)

    @property
    def voc(self) -> VOC:
        return self.get(VOC)

    @property
    def voc_index(self) -> VOCIndex:
        return self.get(VOCIndex)

    @property
    def pm25(self) -> PM25:
        return self.get(PM25)

    @property
    def pm10(self) -> PM10:
        return self.get(PM10)

    @property
    def soil_moisture(self) -> SoilMoisture:
        return self.get(SoilMoisture)

    @property
    def water_leak(self) -> WaterLeak:
        return self.get(WaterLeak)

    @property
    def smoke(self) -> Smoke:
        return self.get(Smoke)

    @property
    def carbon_monoxide(self) -> CarbonMonoxide:
        return self.get(CarbonMonoxide)

    @property
    def gas(self) -> Gas:
        return self.get(Gas)

    @property
    def battery_low(self) -> BatteryLow:
        return self.get(BatteryLow)

    @property
    def tamper(self) -> Tamper:
        return self.get(Tamper)

    @property
    def occupancy(self) -> Occupancy:
        return self.get(Occupancy)

    @property
    def presence(self) -> Presence:
        return self.get(Presence)

    @property
    def illuminance(self) -> Illuminance:
        return self.get(Illuminance)

    @property
    def contact(self) -> Contact:
        return self.get(Contact)

    @property
    def battery(self) -> Battery:
        return self.get(Battery)

    @property
    def link_quality(self) -> LinkQuality:
        return self.get(LinkQuality)

    @property
    def power_meter(self) -> PowerMeter:
        return self.get(PowerMeter)

    @property
    def climate(self) -> Climate:
        return self.get(Climate)

    @property
    def climates(self) -> dict[str | None, Climate]:
        return self.all(Climate)

    @property
    def cover(self) -> Cover:
        return self.get(Cover)

    @property
    def covers(self) -> dict[str | None, Cover]:
        return self.all(Cover)

    @property
    def fan(self) -> Fan:
        return self.get(Fan)

    @property
    def fans(self) -> dict[str | None, Fan]:
        return self.all(Fan)

    @property
    def lock(self) -> Lock:
        return self.get(Lock)

    @property
    def locks(self) -> dict[str | None, Lock]:
        return self.all(Lock)

    async def refresh(self) -> None:
        """Ask the device to report every gettable property via `/get`.

        Many battery-powered devices sleep and ignore the request; their state
        only updates on their next report.
        """
        gettable = [key for key, e in self._exposes.items() if e.gettable]
        await self._live.request(gettable)

    @cached_property
    def _exposes(self) -> dict[str, Expose]:
        return {e.key: e for root in self.exposes for e in keyed(root) if e.key}

    def _all_capabilities(self) -> Iterable[Capability]:
        yield from self.capabilities
        yield from self.raw_features


class GroupMember(BaseModel):
    model_config = ConfigDict(frozen=True)

    ieee: IeeeAddress
    endpoint: int | str | None = None


class Group(_Controllable):
    """A Zigbee group. Its capabilities are the controls all members share."""

    id: int
    members: tuple[GroupMember, ...] = ()

    @property
    def member_ieees(self) -> frozenset[str]:
        return frozenset(m.ieee for m in self.members)


class DeviceCollection(Sequence[Device]):
    """An immutable, filterable list of devices."""

    def __init__(self, devices: Iterable[Device] = ()) -> None:
        self._devices = tuple(devices)

    @overload
    def __getitem__(self, index: int) -> Device: ...
    @overload
    def __getitem__(self, index: slice) -> DeviceCollection: ...
    def __getitem__(self, index: int | slice) -> Device | DeviceCollection:
        if isinstance(index, slice):
            return DeviceCollection(self._devices[index])
        return self._devices[index]

    def __len__(self) -> int:
        return len(self._devices)

    def __iter__(self) -> Iterator[Device]:
        return iter(self._devices)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, str):
            return any(identifies(item, d) for d in self._devices)
        return item in self._devices

    def __repr__(self) -> str:
        return f"DeviceCollection({[d.name for d in self._devices]})"

    @property
    def names(self) -> list[str]:
        return [d.name for d in self._devices]

    def with_capability(
        self, kind: type[Capability], *, include_unusable: bool = False
    ) -> DeviceCollection:
        """Devices exposing `kind`.

        The coordinator and unsupported, disabled or not fully interviewed
        devices are skipped unless `include_unusable` is set.
        """
        return self.filter(
            lambda d: (
                (include_unusable or d.usable)
                and any(isinstance(c, kind) for c in d._all_capabilities())
            )
        )

    def with_feature(
        self, key: str, *, include_unusable: bool = False
    ) -> DeviceCollection:
        return self.filter(
            lambda d: (include_unusable or d.usable) and d.has_feature(key)
        )

    def in_room(self, room: str) -> DeviceCollection:
        return self.filter(lambda d: d.room == room)

    def in_group(self, group: Group) -> DeviceCollection:
        return self.filter(lambda d: d.ieee in group.member_ieees)

    def filter(self, predicate: Callable[[Device], bool]) -> DeviceCollection:
        return DeviceCollection(d for d in self._devices if predicate(d))
