import logging
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from sys import float_info
from typing import Any

from pydantic import ValidationError

from z2mify.bridge import BridgeDefinition, BridgeDevice, BridgeGroup
from z2mify.capabilities import (
    AnyCapability,
    Capability,
    build_capabilities,
    shared_controls,
)
from z2mify.device import (
    Device,
    DeviceCollection,
    Group,
    GroupMember,
    normalize_ieee,
)
from z2mify.errors import DeviceNotFound, MalformedPayload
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
from z2mify.live import Commander, LiveEntity, Payload, parse_availability
from z2mify.rooms import RoomResolver, resolve_room

logger = logging.getLogger(__name__)

_MAX_REPORTS_OF_UNKNOWN_NAMES = 1024


@dataclass(frozen=True, slots=True)
class _RegisteredDevice:
    device: Device
    entry: BridgeDevice
    live: LiveEntity


@dataclass(frozen=True, slots=True)
class _RegisteredGroup:
    group: Group
    live: LiveEntity


@dataclass(frozen=True, slots=True, kw_only=True)
class _PendingState:
    name: str
    payload: Payload
    at: datetime
    retained: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _PendingAvailability:
    name: str
    available: bool
    at: datetime
    retained: bool


def _validate_state_numbers(value: object) -> None:
    match value:
        case float() if not isfinite(value):
            raise MalformedPayload("State contains a non-finite number")
        case int() if abs(value) > float_info.max:
            raise MalformedPayload(
                "State contains an integer outside the finite float range"
            )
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
        self._devices: dict[str, _RegisteredDevice] = {}
        self._groups: dict[int, _RegisteredGroup] = {}
        self._group_entries: dict[int, BridgeGroup] = {}
        self._by_name: dict[str, _RegisteredDevice | _RegisteredGroup] = {}
        self._pending: deque[_PendingState | _PendingAvailability] = deque(
            maxlen=_MAX_REPORTS_OF_UNKNOWN_NAMES
        )
        self._skipped: list[str] = []
        self.devices_loaded = False
        self.groups_loaded = False

    def reset_readiness(self) -> None:
        self.devices_loaded = False
        self.groups_loaded = False

    @property
    def devices(self) -> DeviceCollection:
        devices = (record.device for record in self._devices.values())
        return DeviceCollection(sorted(devices, key=lambda d: d.name))

    @property
    def groups(self) -> list[Group]:
        groups = (record.group for record in self._groups.values())
        return sorted(groups, key=lambda g: g.name)

    def device(self, name: str | None = None, *, ieee: str | None = None) -> Device:
        if (name is None) == (ieee is None):
            raise TypeError("Pass exactly one of name or ieee")
        if ieee is not None:
            found = self._devices.get(normalize_ieee(ieee))
            if found is None:
                raise DeviceNotFound(f"No device with IEEE address {ieee!r}")
            return found.device
        record = self._by_name.get(name) if name is not None else None
        if not isinstance(record, _RegisteredDevice):
            raise DeviceNotFound(f"No device named {name!r}")
        return record.device

    def group(self, name: str) -> Group:
        found = self.find_group(name)
        if found is None:
            raise DeviceNotFound(f"No group named {name!r}")
        return found

    def find_group(self, name: str) -> Group | None:
        record = self._by_name.get(name)
        return record.group if isinstance(record, _RegisteredGroup) else None

    def rooms(self) -> list[str]:
        rooms = {
            r.device.room for r in self._devices.values() if r.device.room is not None
        }
        return sorted(rooms)

    def is_known(self, name: str) -> bool:
        return name in self._by_name

    def take_skipped(self) -> list[str]:
        skipped, self._skipped = self._skipped, []
        return skipped

    def apply_devices(self, payload: object, at: datetime) -> list[AnyEvent]:
        entries = _entries(payload)
        devices: dict[str, _RegisteredDevice] = {}
        for entry in entries:
            record = self._read_device(entry)
            if record is not None:
                devices[record.device.ieee] = record

        if entries and not devices:
            return []

        events = _registry_changes(self._devices, devices, at)
        for ieee in self._devices.keys() - devices.keys():
            self._devices[ieee].live.detach()

        self._devices = devices
        self.devices_loaded = True
        self._rebuild_groups()
        events.extend(self._replay_pending())
        return events

    def apply_groups(self, payload: object) -> list[AnyEvent]:
        entries = _entries(payload)
        groups: dict[int, BridgeGroup] = {}
        for entry in entries:
            try:
                parsed = BridgeGroup.model_validate(entry)
            except ValidationError as error:
                logger.warning("Skipping malformed group entry: %s", error)
                self._skipped.append(f"Malformed group entry: {_reason(error)}")
                continue
            groups[parsed.id] = parsed
        if entries and not groups:
            return []
        for group_id in self._groups.keys() - groups.keys():
            self._groups[group_id].live.detach()
        self._group_entries = groups
        self.groups_loaded = True
        self._rebuild_groups()
        return self._replay_pending()

    def apply_state(
        self, name: str, payload: object, at: datetime, *, retained: bool = False
    ) -> list[AnyEvent]:
        if not isinstance(payload, dict):
            raise MalformedPayload(
                f"Expected a JSON object, got {type(payload).__name__}"
            )
        _validate_state_numbers(payload)
        record = self._by_name.get(name)
        if record is None:
            self._pending.append(
                _PendingState(
                    name=name, payload=dict(payload), at=at, retained=retained
                )
            )
            return []
        if isinstance(record, _RegisteredGroup):
            record.live.merge(payload, at)
            return []
        device = record.device
        touched = [c for c in _capabilities(device) if set(c.keys) & payload.keys()]
        before = [c.value for c in touched]
        record.live.merge(payload, at)
        state = device.state
        changes: list[ValueChanged[Any]] = [
            ValueChanged(
                at=at,
                device=device,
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
            device=device,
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
            raise MalformedPayload(f"Unknown availability payload {payload!r}")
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
        record = self._by_name.get(report.name)
        if record is None:
            self._pending.append(report)
            return []
        if record.live.available == report.available:
            return []
        record.live.available = report.available
        if isinstance(record, _RegisteredDevice):
            return [
                AvailabilityChanged(
                    at=report.at,
                    device=record.device,
                    available=report.available,
                    retained=report.retained,
                )
            ]
        return []

    def _read_device(self, entry: object) -> _RegisteredDevice | None:
        try:
            parsed = BridgeDevice.model_validate(entry)
        except ValidationError as error:
            logger.warning("Skipping malformed device entry: %s", error)
            self._skipped.append(f"Malformed device entry: {_reason(error)}")
            match entry:
                case {"ieee_address": str(address)}:
                    return self._devices.get(normalize_ieee(address))
            return None
        ieee = normalize_ieee(parsed.ieee_address)
        known = self._devices.get(ieee)
        if known is not None and known.entry == parsed:
            return known
        live = (
            known.live
            if known is not None
            else LiveEntity(parsed.friendly_name, self._commander)
        )
        device = self._build_device(parsed, ieee, live)
        return _RegisteredDevice(device, parsed, live)

    def _build_device(
        self, parsed: BridgeDevice, ieee: str, live: LiveEntity
    ) -> Device:
        live.name = parsed.friendly_name
        definition = parsed.definition or BridgeDefinition()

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
            capabilities=tuple(capabilities),
            raw_features=tuple(raw),
            exposes=tuple(exposes),
        )
        device.bound(live)
        room = resolve_room(device, self._rooms)
        return device.model_copy(update={"room": room}) if room else device

    def _rebuild_groups(self) -> None:
        groups: dict[int, _RegisteredGroup] = {}
        for group_id, entry in self._group_entries.items():
            registered = self._groups.get(group_id)
            live = (
                registered.live
                if registered is not None
                else LiveEntity(entry.friendly_name, self._commander)
            )
            live.name = entry.friendly_name
            members = [
                (self._devices.get(normalize_ieee(m.ieee_address)), m.endpoint)
                for m in entry.members
            ]
            known = [
                _member_capabilities(record, endpoint)
                for record, endpoint in members
                if record is not None
            ]
            controls = shared_controls(known if len(known) == len(members) else [])
            group = Group(
                name=entry.friendly_name,
                id=group_id,
                members=tuple(
                    GroupMember(ieee=m.ieee_address, endpoint=m.endpoint)
                    for m in entry.members
                ),
                capabilities=tuple(controls),
            )
            groups[group_id] = _RegisteredGroup(group.bound(live), live)
        self._groups = groups
        groups_by_name = {r.group.name: r for r in groups.values()}
        devices_by_name = {r.device.name: r for r in self._devices.values()}
        self._by_name = {**groups_by_name, **devices_by_name}


def _entries(payload: object) -> list[object]:
    if not isinstance(payload, list):
        raise MalformedPayload(f"Expected a JSON list, got {type(payload).__name__}")
    return payload


def _reason(error: ValidationError) -> str:
    return "; ".join(
        ": ".join(filter(None, (".".join(map(str, detail["loc"])), detail["msg"])))
        for detail in error.errors(include_url=False, include_input=False)
    )


def _registry_changes(
    previous: Mapping[str, _RegisteredDevice],
    devices: Mapping[str, _RegisteredDevice],
    at: datetime,
) -> list[AnyEvent]:
    events: list[AnyEvent] = []
    for ieee, record in devices.items():
        device = record.device
        known = previous.get(ieee)
        if known is None:
            events.append(DeviceAdded(at=at, device=device))
            continue
        old = known.device
        renamed = old.name != device.name
        if renamed:
            events.append(DeviceRenamed(at=at, device=device, old_name=old.name))
        if _updated(old, device, renamed=renamed):
            events.append(DeviceUpdated(at=at, device=device))
    events.extend(
        DeviceRemoved(at=at, device=record.device)
        for ieee, record in previous.items()
        if ieee not in devices
    )
    return events


def _updated(old: Device, device: Device, *, renamed: bool) -> bool:
    if old is device:
        return False
    covered_by_rename_event = {"name", "room"} if renamed else set()
    return any(
        getattr(old, field) != getattr(device, field)
        for field in Device.model_fields
        if field not in covered_by_rename_event
    )


def _actions(report: StateReported) -> Iterator[Action]:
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
    record: _RegisteredDevice, endpoint: int | str | None
) -> tuple[Capability, ...]:
    device = record.device
    if endpoint is None:
        return device.capabilities
    key = str(endpoint)
    name = record.entry.endpoint_name(key)
    specific = tuple(c for c in device.capabilities if c.endpoint in (key, name))
    overridden = {c.type for c in specific}
    return specific + tuple(
        c
        for c in device.capabilities
        if c.endpoint is None and c.type not in overridden
    )
