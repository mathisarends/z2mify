from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, overload

from pydantic import (
    BaseModel,
    ConfigDict,
    JsonValue,
    PrivateAttr,
    computed_field,
)

from z2mify.capabilities import (
    AnyCapability,
    Battery,
    Capability,
    Contact,
    Humidity,
    Illuminance,
    Light,
    LinkQuality,
    Occupancy,
    PowerMeter,
    Pressure,
    RawFeature,
    Switch,
    Temperature,
    find_default,
)
from z2mify.errors import CapabilityNotSupported
from z2mify.exposes import Expose, validate_write
from z2mify.live import LiveEntity


class DeviceState(BaseModel):
    """A snapshot of everything known about a device or group right now."""

    model_config = ConfigDict(frozen=True)

    raw: dict[str, JsonValue]
    """The merged state payloads, as Zigbee2MQTT published them."""
    values: dict[str, Any]
    """Capability name to typed value, e.g. `{"temperature": 21.5}`."""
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
            values={c.name: c.value for c in self._all_capabilities()},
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
        unchanged.
        """
        self._validate(payload)
        await self._live.send(dict(payload), confirm=confirm)

    def _validate(self, payload: Mapping[str, JsonValue]) -> None:
        pass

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

    ieee: str
    type: str
    model: str | None = None
    vendor: str | None = None
    description: str | None = None
    power_source: str | None = None
    room: str | None = None
    supported: bool = True
    interview_completed: bool = True
    disabled: bool = False
    raw_features: tuple[RawFeature, ...] = ()

    _endpoint_names: dict[str, str] = PrivateAttr(default_factory=dict)
    _exposes: dict[str, Expose] = PrivateAttr(default_factory=dict)

    @property
    def is_coordinator(self) -> bool:
        return self.type == "Coordinator"

    @property
    def usable(self) -> bool:
        """Whether capability queries include this device by default."""
        return (
            not self.is_coordinator
            and self.supported
            and self.interview_completed
            and not self.disabled
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def available(self) -> bool | None:
        """`None` when Zigbee2MQTT's availability tracking is disabled."""
        return self._live.available

    @computed_field  # type: ignore[prop-decorator]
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
    def occupancy(self) -> Occupancy:
        return self.get(Occupancy)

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

    async def refresh(self) -> None:
        """Ask the device to report every gettable property via `/get`.

        Many battery-powered devices sleep and ignore the request; their state
        only updates on their next report.
        """
        await self._live.request([k for k, e in self._exposes.items() if e.gettable])

    def _validate(self, payload: Mapping[str, JsonValue]) -> None:
        for key, value in payload.items():
            expose = self._exposes.get(key)
            if expose is not None:
                validate_write(expose, value)

    def _all_capabilities(self) -> Iterable[Capability]:
        yield from self.capabilities
        yield from self.raw_features


class GroupMember(BaseModel):
    model_config = ConfigDict(frozen=True)

    ieee: str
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
    def __getitem__(self, index: slice) -> "DeviceCollection": ...
    def __getitem__(self, index: int | slice) -> "Device | DeviceCollection":
        if isinstance(index, slice):
            return DeviceCollection(self._devices[index])
        return self._devices[index]

    def __len__(self) -> int:
        return len(self._devices)

    def __iter__(self) -> Iterator[Device]:
        return iter(self._devices)

    def __contains__(self, item: object) -> bool:
        if isinstance(item, str):
            return any(item in (d.name, d.ieee) for d in self._devices)
        return item in self._devices

    def __repr__(self) -> str:
        return f"DeviceCollection({[d.name for d in self._devices]})"

    @property
    def names(self) -> list[str]:
        return [d.name for d in self._devices]

    def with_capability(
        self, kind: type[Capability], *, include_unusable: bool = False
    ) -> "DeviceCollection":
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

    def in_room(self, room: str) -> "DeviceCollection":
        return self.filter(lambda d: d.room == room)

    def in_group(self, group: Group) -> "DeviceCollection":
        return self.filter(lambda d: d.ieee in group.member_ieees)

    def filter(self, predicate: Callable[[Device], bool]) -> "DeviceCollection":
        return DeviceCollection(d for d in self._devices if predicate(d))
