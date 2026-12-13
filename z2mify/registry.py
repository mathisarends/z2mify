"""The device registry and state cache, fed with decoded Zigbee2MQTT payloads.

Everything here is synchronous and transport-free; the client routes topics to
these methods and publishes the returned events.
"""

import logging
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from sys import float_info
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from z2mify.capabilities import (
    AnyCapability,
    Capability,
    build_capabilities,
    shared_controls,
)
from z2mify.device import (
    Device,
    DeviceCollection,
    DeviceType,
    Group,
    GroupMember,
    normalize_ieee,
)
from z2mify.errors import DeviceNotFound
from z2mify.events import (
    Action,
    AnyEvent,
    AvailabilityChanged,
    DeviceAdded,
    DeviceRemoved,
    DeviceRenamed,
    DeviceUpdated,
    StateReported,
    ValueChanged,
)
from z2mify.exposes import salvage_exposes
from z2mify.live import Commander, LiveEntity, parse_availability
from z2mify.rooms import RoomResolver, resolve_room

logger = logging.getLogger(__name__)

# State for names the registry does not know yet, e.g. a retained state that
# arrives before `bridge/devices`, or a device's new name before the rename.
_MAX_PENDING = 1024


class _Definition(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    vendor: str | None = None
    description: str | None = None
    exposes: list[object] = Field(default_factory=list)


class _BridgeEndpoint(BaseModel):
    name: str | None = None


class _BridgeDevice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ieee_address: str
    friendly_name: str
    type: DeviceType = DeviceType.UNKNOWN
    power_source: str | None = None
    supported: bool = True
    interview_completed: bool = True
    disabled: bool = False
    endpoints: dict[str, _BridgeEndpoint] = Field(default_factory=dict)
    definition: _Definition | None = None


class _BridgeGroupMember(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ieee_address: str
    endpoint: int | str | None = None


class _BridgeGroup(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    friendly_name: str
    members: list[_BridgeGroupMember] = Field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class _PendingState:
    name: str
    payload: Mapping[str, Any]
    at: datetime
    retained: bool


@dataclass(frozen=True, kw_only=True)
class _PendingAvailability:
    name: str
    available: bool
    at: datetime
    retained: bool


def _validate_state_numbers(value: object) -> None:
    match value:
        case float() if not isfinite(value):
            raise ValueError("State contains a non-finite number")
        case int() if abs(value) > float_info.max:
            raise ValueError("State contains an integer outside the finite float range")
        case dict():
            for entry in value.values():
                _validate_state_numbers(entry)
        case list():
            for entry in value:
                _validate_state_numbers(entry)


class Registry:
    def __init__(self, commander: Commander | None, rooms: RoomResolver | None) -> None:
        self._commander = commander
        self._rooms = rooms
        self._devices: dict[str, Device] = {}
        self._device_entries: dict[str, object] = {}
        self._device_live: dict[str, LiveEntity] = {}
        self._groups: dict[int, Group] = {}
        self._group_entries: dict[int, _BridgeGroup] = {}
        self._group_live: dict[int, LiveEntity] = {}
        self._by_name: dict[str, Device | Group] = {}
        self._pending: deque[_PendingState | _PendingAvailability] = deque(
            maxlen=_MAX_PENDING
        )
        self._skipped: list[str] = []
        self.devices_loaded = False
        self.groups_loaded = False

    def reset_readiness(self) -> None:
        self.devices_loaded = False
        self.groups_loaded = False

    @property
    def devices(self) -> DeviceCollection:
        return DeviceCollection(sorted(self._devices.values(), key=lambda d: d.name))

    @property
    def groups(self) -> list[Group]:
        return sorted(self._groups.values(), key=lambda g: g.name)

    def device(self, name: str | None = None, *, ieee: str | None = None) -> Device:
        if (name is None) == (ieee is None):
            raise TypeError("Pass exactly one of name or ieee")
        if ieee is not None:
            found = self._devices.get(normalize_ieee(ieee))
            if found is None:
                raise DeviceNotFound(f"No device with IEEE address {ieee!r}")
            return found
        entity = self._by_name.get(name) if name is not None else None
        if not isinstance(entity, Device):
            raise DeviceNotFound(f"No device named {name!r}")
        return entity

    def group(self, name: str) -> Group:
        found = self.find_group(name)
        if found is None:
            raise DeviceNotFound(f"No group named {name!r}")
        return found

    def find_group(self, name: str) -> Group | None:
        entity = self._by_name.get(name)
        return entity if isinstance(entity, Group) else None

    def rooms(self) -> list[str]:
        return sorted({d.room for d in self._devices.values() if d.room is not None})

    def is_known(self, name: str) -> bool:
        return name in self._by_name

    def take_skipped(self) -> list[str]:
        """What was left out of the registry since the last call, and why."""
        skipped, self._skipped = self._skipped, []
        return skipped

    def apply_devices(self, payload: object, at: datetime) -> list[AnyEvent]:
        entries = _entries(payload)
        devices: dict[str, Device] = {}
        device_entries: dict[str, object] = {}
        for entry in entries:
            device = self._read_device(entry)
            if device is not None:
                devices[device.ieee] = device
                device_entries[device.ieee] = entry

        if entries and not devices:
            return []

        events = _registry_changes(self._devices, devices, at)
        for ieee in self._devices.keys() - devices.keys():
            self._device_live.pop(ieee).detach()

        self._devices = devices
        self._device_entries = device_entries
        self.devices_loaded = True
        self._rebuild_groups()
        events.extend(self._replay_pending())
        return events

    def apply_groups(self, payload: object) -> list[AnyEvent]:
        entries = _entries(payload)
        groups: dict[int, _BridgeGroup] = {}
        for entry in entries:
            try:
                parsed = _BridgeGroup.model_validate(entry)
            except ValidationError as error:
                logger.warning("Skipping malformed group entry: %s", error)
                self._skipped.append(f"Malformed group entry: {_reason(error)}")
                continue
            groups[parsed.id] = parsed
        if entries and not groups:
            return []
        for group_id in set(self._group_live) - set(groups):
            self._group_live.pop(group_id).detach()
        self._group_entries = groups
        self.groups_loaded = True
        self._rebuild_groups()
        return self._replay_pending()

    def apply_state(
        self, name: str, payload: object, at: datetime, *, retained: bool = False
    ) -> list[AnyEvent]:
        if not isinstance(payload, dict):
            raise ValueError(f"Expected a JSON object, got {type(payload).__name__}")
        _validate_state_numbers(payload)
        entity = self._by_name.get(name)
        if entity is None:
            self._pending.append(
                _PendingState(
                    name=name, payload=dict(payload), at=at, retained=retained
                )
            )
            return []
        live = entity._live
        if not isinstance(entity, Device):
            live.merge(payload, at)
            return []
        touched = [c for c in _capabilities(entity) if set(c.keys) & payload.keys()]
        before = [c.value for c in touched]
        live.merge(payload, at)
        state = entity.state
        changes: list[ValueChanged[Any]] = [
            ValueChanged(
                at=at,
                device=entity,
                device_state=state,
                capability=c,
                old=old,
                new=new,
                retained=retained,
            )
            for c, old in zip(touched, before, strict=True)
            if (new := c.value) != old
        ]
        report = StateReported(
            at=at,
            device=entity,
            device_state=state,
            payload=payload,
            changed=tuple(dict.fromkeys(c.capability.name for c in changes)),
            retained=retained,
        )
        return [report, *changes, *_actions(report)]

    def apply_availability(
        self, name: str, payload: object, at: datetime, *, retained: bool = False
    ) -> list[AnyEvent]:
        available = parse_availability(payload)
        if available is None:
            raise ValueError(f"Unknown availability payload {payload!r}")
        return self._set_availability(
            _PendingAvailability(
                name=name, available=available, at=at, retained=retained
            )
        )

    def _replay_pending(self) -> list[AnyEvent]:
        events: list[AnyEvent] = []
        for _ in range(len(self._pending)):
            report = self._pending.popleft()
            if report.name not in self._by_name:
                self._pending.append(report)
                continue
            match report:
                case _PendingState():
                    events.extend(
                        self.apply_state(
                            report.name,
                            report.payload,
                            report.at,
                            retained=report.retained,
                        )
                    )
                case _PendingAvailability():
                    events.extend(self._set_availability(report))
        return events

    def _set_availability(self, report: _PendingAvailability) -> list[AnyEvent]:
        entity = self._by_name.get(report.name)
        if entity is None:
            self._pending.append(report)
            return []
        live = entity._live
        if live.available == report.available:
            return []
        live.available = report.available
        if isinstance(entity, Device):
            return [
                AvailabilityChanged(
                    at=report.at,
                    device=entity,
                    available=report.available,
                    retained=report.retained,
                )
            ]
        return []

    def _read_device(self, entry: object) -> Device | None:
        try:
            parsed = _BridgeDevice.model_validate(entry)
        except ValidationError as error:
            logger.warning("Skipping malformed device entry: %s", error)
            self._skipped.append(f"Malformed device entry: {_reason(error)}")
            match entry:
                case {"ieee_address": str(address)}:
                    # A malformed entry is no evidence that the device left.
                    return self._devices.get(normalize_ieee(address))
            return None
        ieee = normalize_ieee(parsed.ieee_address)
        known = self._devices.get(ieee)
        if known is not None and self._device_entries.get(ieee) == entry:
            return known
        return self._build_device(parsed, ieee)

    def _build_device(self, parsed: _BridgeDevice, ieee: str) -> Device:
        live = self._device_live.get(ieee)
        if live is None:
            live = self._device_live[ieee] = LiveEntity(
                parsed.friendly_name, self._commander
            )
        live.name = parsed.friendly_name
        definition = parsed.definition or _Definition()

        def skip(error: ValidationError) -> None:
            name = parsed.friendly_name
            logger.warning("Skipping malformed expose of %r: %s", name, error)
            self._skipped.append(f"Malformed expose of {name!r}: {_reason(error)}")

        exposes = salvage_exposes(definition.exposes, on_malformed=skip)
        capabilities, raw = build_capabilities(exposes)
        device = Device(
            name=parsed.friendly_name,
            ieee=ieee,
            type=parsed.type,
            model=definition.model,
            vendor=definition.vendor,
            description=definition.description,
            power_source=parsed.power_source,
            supported=parsed.supported,
            interview_completed=parsed.interview_completed,
            disabled=parsed.disabled,
            capabilities=tuple(c.bound(live) for c in capabilities),
            raw_features=tuple(r.bound(live) for r in raw),
            exposes=tuple(exposes),
        )
        device._live = live
        device._endpoint_names = {
            key: endpoint.name
            for key, endpoint in parsed.endpoints.items()
            if endpoint.name is not None
        }
        room = resolve_room(device, self._rooms)
        return device.model_copy(update={"room": room}) if room else device

    def _rebuild_groups(self) -> None:
        groups: dict[int, Group] = {}
        for group_id, entry in self._group_entries.items():
            live = self._group_live.get(group_id)
            if live is None:
                live = self._group_live[group_id] = LiveEntity(
                    entry.friendly_name, self._commander
                )
            live.name = entry.friendly_name
            members = [
                (self._devices.get(normalize_ieee(m.ieee_address)), m.endpoint)
                for m in entry.members
            ]
            controls = shared_controls(
                [
                    _member_capabilities(d, endpoint)
                    for d, endpoint in members
                    if d is not None
                ]
                if all(d is not None for d, _ in members)
                else []
            )
            group = Group(
                name=entry.friendly_name,
                id=group_id,
                members=tuple(
                    GroupMember(ieee=m.ieee_address, endpoint=m.endpoint)
                    for m in entry.members
                ),
                capabilities=tuple(c.bound(live) for c in controls),
            )
            group._live = live
            groups[group_id] = group
        self._groups = groups
        by_name: dict[str, Device | Group] = {g.name: g for g in groups.values()}
        by_name.update({d.name: d for d in self._devices.values()})
        self._by_name = by_name


def _entries(payload: object) -> list[object]:
    if not isinstance(payload, list):
        raise ValueError(f"Expected a JSON list, got {type(payload).__name__}")
    return payload


def _reason(error: ValidationError) -> str:
    """The error on one line, without quoting the payload like `str(error)`."""
    return "; ".join(
        ": ".join(filter(None, (".".join(map(str, detail["loc"])), detail["msg"])))
        for detail in error.errors(include_url=False, include_input=False)
    )


def _registry_changes(
    previous: Mapping[str, Device], devices: Mapping[str, Device], at: datetime
) -> list[AnyEvent]:
    events: list[AnyEvent] = []
    for ieee, device in devices.items():
        old = previous.get(ieee)
        if old is None:
            events.append(DeviceAdded(at=at, device=device))
            continue
        renamed = old.name != device.name
        if renamed:
            events.append(DeviceRenamed(at=at, device=device, old_name=old.name))
        if _updated(old, device, renamed=renamed):
            events.append(DeviceUpdated(at=at, device=device))
    events.extend(
        DeviceRemoved(at=at, device=device)
        for ieee, device in previous.items()
        if ieee not in devices
    )
    return events


def _updated(old: Device, device: Device, *, renamed: bool) -> bool:
    if old is device:
        return False
    # `bridge/devices` also repeats on changes no `Device` field shows, such as
    # bindings. A rename usually moves the room, which `DeviceRenamed` covers.
    covered = {"name", "room"} if renamed else set()
    return any(
        getattr(old, field) != getattr(device, field)
        for field in Device.model_fields
        if field not in covered
    )


def _actions(report: StateReported) -> Iterator[Action]:
    # A retained action is historical. A live repeat is a new button press.
    if report.retained:
        return
    keys = {
        feature.key: feature.endpoint
        for feature in report.device.raw_features
        if feature.feature == "action" and feature.key is not None
    }
    keys.setdefault("action", None)
    for key, endpoint in keys.items():
        value = report.payload.get(key)
        if isinstance(value, str) and value.strip():
            yield Action(
                at=report.at,
                device=report.device,
                device_state=report.device_state,
                action=value,
                key=key,
                endpoint=endpoint,
                payload=report.payload,
            )


def _capabilities(device: Device) -> list[AnyCapability]:
    return [*device.capabilities, *device.raw_features]


def _member_capabilities(
    device: Device, endpoint: int | str | None
) -> tuple[Capability, ...]:
    if endpoint is None:
        return device.capabilities
    key = str(endpoint)
    name = device._endpoint_names.get(key, key)
    specific = tuple(c for c in device.capabilities if c.endpoint in (key, name))
    # An endpoint overrides only controls of the same kind, even when read-only.
    overridden = {c.type for c in specific}
    return specific + tuple(
        c
        for c in device.capabilities
        if c.endpoint is None and c.type not in overridden
    )
