import asyncio
import json
import secrets
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from datetime import datetime
from itertools import chain
from typing import Any, NamedTuple

from z2mify.client import Z2M, Timing
from z2mify.errors import ConnectionFailed
from z2mify.exposes import Access, keyed, parse_exposes
from z2mify.live import BridgeTopic, Payload
from z2mify.transport import Message, Session, Transport

_READ = int(Access.PUBLISHED)
_READ_WRITE = int(Access.PUBLISHED | Access.SETTABLE | Access.GETTABLE)


class RecordedCommand(NamedTuple):
    name: str
    command: str
    payload: Payload


class FakeZ2M(Transport):
    def __init__(
        self,
        *,
        base_topic: str = "zigbee2mqtt",
        devices: Iterable[Mapping[str, Any]] = (),
        groups: Iterable[Mapping[str, Any]] = (),
        publish_registry: bool = True,
        respond_to_commands: bool = True,
        cache_state: bool = True,
    ) -> None:
        self.base_topic = base_topic
        self.respond_to_commands = respond_to_commands
        self._cache_state = cache_state
        self.online = True
        self.commands: list[RecordedCommand] = []
        self._devices: list[dict[str, Any]] = [dict(d) for d in devices]
        self._groups: list[dict[str, Any]] = [dict(g) for g in groups]
        self._states: dict[str, Payload] = {}
        self._retained: dict[str, bytes] = {}
        self._sessions: set[_FakeSession] = set()
        self._publish_registry = publish_registry
        self._publish_startup()

    def client(
        self,
        *,
        client_id: str | None = None,
        ready_timeout_seconds: float | None = 2.0,
        rooms: Mapping[str, str] | Callable[[Any], str | None] | None = None,
        command_timeout_seconds: float = 5.0,
        sync_timeout_seconds: float = 5.0,
        min_reconnect_delay_seconds: float = 0.01,
        max_reconnect_delay_seconds: float = 0.05,
        clock: Callable[[], datetime] | None = None,
    ) -> Z2M:
        return Z2M(
            base_topic=self.base_topic,
            client_id=client_id,
            rooms=rooms,
            timing=Timing(
                ready_timeout_seconds=ready_timeout_seconds,
                command_timeout_seconds=command_timeout_seconds,
                sync_timeout_seconds=sync_timeout_seconds,
                min_reconnect_delay_seconds=min_reconnect_delay_seconds,
                max_reconnect_delay_seconds=max_reconnect_delay_seconds,
            ),
            transport=self,
            clock=clock,
        )

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[Session, None]:
        if not self.online:
            raise ConnectionFailed("FakeZ2M is offline")
        session = _FakeSession(self)
        self._sessions.add(session)
        try:
            yield session
        finally:
            session.close()
            self._sessions.discard(session)

    def add_device(
        self,
        name: str,
        *,
        exposes: Sequence[Mapping[str, Any]] | None = (),
        ieee: str | None = None,
        model: str = "fake",
        vendor: str = "z2mify",
        type: str = "EndDevice",
        power_source: str = "Battery",
        supported: bool = True,
        disabled: bool = False,
        interview_completed: bool = True,
        endpoints: Payload | None = None,
    ) -> str:
        ieee = ieee or f"0x{secrets.token_hex(8)}"
        definition = (
            _definition(model, vendor, exposes) if exposes is not None else None
        )
        self._devices.append(
            {
                "ieee_address": ieee,
                "friendly_name": name,
                "type": type,
                "power_source": power_source,
                "supported": supported,
                "disabled": disabled,
                "interview_completed": interview_completed,
                "endpoints": endpoints if endpoints is not None else {},
                "definition": definition,
            }
        )
        self._publish_devices()
        return ieee

    def update_device(
        self,
        name: str,
        *,
        exposes: Sequence[Mapping[str, Any]] | None = None,
        type: str | None = None,
        power_source: str | None = None,
        supported: bool | None = None,
        disabled: bool | None = None,
        interview_completed: bool | None = None,
        endpoints: Payload | None = None,
    ) -> None:
        requested: Payload = {
            "type": type,
            "power_source": power_source,
            "supported": supported,
            "disabled": disabled,
            "interview_completed": interview_completed,
            "endpoints": endpoints,
        }
        changes = {key: value for key, value in requested.items() if value is not None}
        for device in self._devices:
            if device["friendly_name"] == name:
                if exposes is not None:
                    definition = device.get("definition") or _definition()
                    device["definition"] = {**definition, "exposes": list(exposes)}
                device.update(changes)
        self._publish_devices()

    def remove_device(self, name: str) -> None:
        self._devices = [d for d in self._devices if d["friendly_name"] != name]
        self._states.pop(name, None)
        self._retain(f"{self.base_topic}/{name}", b"")
        self._publish_devices()

    def rename_device(self, old: str, new: str) -> None:
        for device in self._devices:
            if device["friendly_name"] == old:
                device["friendly_name"] = new
        if old in self._states:
            self._states[new] = self._states.pop(old)
            self._retain(f"{self.base_topic}/{old}", b"")
            self._retain(f"{self.base_topic}/{new}", _encode(self._states[new]))
        self._publish_devices()

    def add_group(
        self, name: str, members: Iterable[str], *, group_id: int | None = None
    ) -> None:
        ieees = {d["friendly_name"]: d["ieee_address"] for d in self._devices}
        self._groups.append(
            {
                "id": group_id if group_id is not None else len(self._groups) + 1,
                "friendly_name": name,
                "members": [{"ieee_address": ieees[m], "endpoint": 1} for m in members],
                "scenes": [],
            }
        )
        self._publish_groups()

    def state(self, name: str) -> Payload:
        return dict(self._states.get(name, {}))

    async def report(
        self, name: str, payload: Mapping[str, Any], *, retain: bool = True
    ) -> None:
        state = self._states.setdefault(name, {})
        state.update(payload)
        topic = f"{self.base_topic}/{name}"
        self.publish(
            topic, _encode(state if self._cache_state else payload), retain=retain
        )
        advertised_actions = self._action_keys.get(name, set())
        for key in payload:
            named_like_action = key == "action" or key.startswith("action_")
            is_transient = named_like_action or key in advertised_actions
            if is_transient:
                state.pop(key, None)
        await self.settle()

    async def set_availability(self, name: str, *, online: bool) -> None:
        payload = {"state": "online" if online else "offline"}
        self.publish(
            f"{self.base_topic}/{name}/availability", _encode(payload), retain=True
        )
        await self.settle()

    async def set_bridge_state(self, *, online: bool) -> None:
        self._publish_bridge_state(online=online)
        await self.settle()

    async def drop_connections(self) -> None:
        for session in list(self._sessions):
            session.close()
        await self.settle()

    async def settle(self) -> None:
        for _ in range(1000):
            await asyncio.sleep(0)
            if not any(s.pending for s in self._sessions):
                break
        for _ in range(3):
            await asyncio.sleep(0)

    def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        if retain:
            self._retain(topic, payload)
        for session in list(self._sessions):
            session.deliver(Message(topic, payload, retain=False))

    def handle_client_publish(
        self, topic: str, payload: bytes, *, retain: bool
    ) -> None:
        self.publish(topic, payload, retain=retain)
        prefix = f"{self.base_topic}/"
        if not topic.startswith(prefix):
            return
        name, _, command = topic.removeprefix(prefix).rpartition("/")
        if command not in ("set", "get") or not name:
            return
        body: Payload = json.loads(payload) if payload else {}
        self.commands.append(RecordedCommand(name, command, body))
        if not self.respond_to_commands:
            return
        if command == "set":
            for target in [name, *self._members_of(name)]:
                self._apply_set(target, body)
        else:
            state = self._states.get(name, {})
            self.publish(f"{prefix}{name}", _encode(state), retain=True)

    def retained(self, topic_filter: str) -> list[Message]:
        return [
            Message(topic, payload, retain=True)
            for topic, payload in self._retained.items()
            if _topic_matches(topic_filter, topic)
        ]

    def _apply_set(self, name: str, body: Payload) -> None:
        state = self._states.setdefault(name, {})
        for key, value in body.items():
            if key == "transition":
                continue
            if isinstance(value, str) and value.upper() == "TOGGLE":
                value = "OFF" if state.get(key) == "ON" else "ON"
            stops_cover = value == "STOP" and key.startswith("state")
            if stops_cover:
                value = state.get(key, "OPEN")
            previous = state.get(key)
            if isinstance(value, dict) and isinstance(previous, dict):
                value = {**previous, **value}
            state[key] = value
        self.publish(f"{self.base_topic}/{name}", _encode(state), retain=True)

    def _members_of(self, group_name: str) -> list[str]:
        names = {d["ieee_address"]: d["friendly_name"] for d in self._devices}
        for group in self._groups:
            if group["friendly_name"] == group_name:
                return [
                    names[m["ieee_address"]]
                    for m in group["members"]
                    if m["ieee_address"] in names
                ]
        return []

    def _retain(self, topic: str, payload: bytes) -> None:
        if payload:
            self._retained[topic] = payload
        else:
            self._retained.pop(topic, None)

    def _publish_startup(self) -> None:
        if self._publish_registry:
            self._publish_bridge_state(online=True)
        self._publish_devices()
        self._publish_groups()

    def _publish_bridge_state(self, *, online: bool) -> None:
        payload = {"state": "online" if online else "offline"}
        self.publish(
            f"{self.base_topic}/{BridgeTopic.STATE}", _encode(payload), retain=True
        )

    def _publish_devices(self) -> None:
        self._action_keys = {
            name: _advertised_actions(device)
            for device in self._devices
            if isinstance(name := device.get("friendly_name"), str)
        }
        if self._publish_registry:
            self.publish(
                f"{self.base_topic}/{BridgeTopic.DEVICES}",
                _encode(self._devices),
                retain=True,
            )

    def _publish_groups(self) -> None:
        if self._publish_registry:
            self.publish(
                f"{self.base_topic}/{BridgeTopic.GROUPS}",
                _encode(self._groups),
                retain=True,
            )


class _FakeSession(Session):
    def __init__(self, broker: FakeZ2M) -> None:
        self._broker = broker
        self._filters: list[str] = []
        self._queue: asyncio.Queue[Message | None] = asyncio.Queue()
        self._closed = False

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    async def subscribe(self, topic_filter: str) -> None:
        self._check_open()
        self._filters.append(topic_filter)
        for message in self._broker.retained(topic_filter):
            self._queue.put_nowait(message)

    async def publish(
        self, topic: str, payload: bytes, *, retain: bool = False
    ) -> None:
        self._check_open()
        self._broker.handle_client_publish(topic, payload, retain=retain)

    async def messages(self) -> AsyncIterator[Message]:
        while True:
            message = await self._queue.get()
            if message is None:
                raise ConnectionFailed("FakeZ2M dropped the connection")
            yield message

    def deliver(self, message: Message) -> None:
        if not self._closed and any(
            _topic_matches(f, message.topic) for f in self._filters
        ):
            self._queue.put_nowait(message)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put_nowait(None)

    def _check_open(self) -> None:
        if self._closed:
            raise ConnectionFailed("FakeZ2M session is closed")


def light(
    *,
    brightness: bool = True,
    # smelt: ignore[modeling/anonymous-tuple-record] -- With a NamedTuple, type checkers reject `color_temp=(150, 500)`.
    color_temp: tuple[int, int] | None = (153, 500),
    color: bool = False,
) -> Payload:
    features: list[Payload] = [
        {
            "type": "binary",
            "name": "state",
            "property": "state",
            "access": _READ_WRITE,
            "value_on": "ON",
            "value_off": "OFF",
            "value_toggle": "TOGGLE",
        },
    ]
    if brightness:
        features.append(
            numeric("brightness", access=_READ_WRITE, value_min=0, value_max=254)
        )
    if color_temp is not None:
        low, high = color_temp
        features.append(
            numeric(
                "color_temp",
                unit="mired",
                access=_READ_WRITE,
                value_min=low,
                value_max=high,
            )
        )
    if color:
        features.append(
            {
                "type": "composite",
                "name": "color_xy",
                "property": "color",
                "access": _READ_WRITE,
                "features": [
                    numeric("x", access=_READ_WRITE),
                    numeric("y", access=_READ_WRITE),
                ],
            }
        )
    return {"type": "light", "features": [*features]}


def numeric(
    name: str,
    *,
    unit: str | None = None,
    access: int = _READ,
    value_min: float | None = None,
    value_max: float | None = None,
    endpoint: str | None = None,
) -> Payload:
    expose: Payload = {
        "type": "numeric",
        "name": name,
        "property": _key(name, endpoint),
        "access": access,
    }
    for field, value in (
        ("unit", unit),
        ("value_min", value_min),
        ("value_max", value_max),
        ("endpoint", endpoint),
    ):
        if value is not None:
            expose[field] = value
    return expose


def binary(
    name: str,
    *,
    value_on: Any = True,
    value_off: Any = False,
    access: int = _READ,
) -> Payload:
    return {
        "type": "binary",
        "name": name,
        "property": name,
        "access": access,
        "value_on": value_on,
        "value_off": value_off,
    }


def switch(
    *,
    endpoint: str | None = None,
    access: int = _READ_WRITE,
) -> Payload:
    state: Payload = {
        "type": "binary",
        "name": "state",
        "property": _key("state", endpoint),
        "access": access,
        "value_on": "ON",
        "value_off": "OFF",
        "value_toggle": "TOGGLE",
    }
    if endpoint is not None:
        state["endpoint"] = endpoint
        return {"type": "switch", "endpoint": endpoint, "features": [state]}
    return {"type": "switch", "features": [state]}


def _definition(
    model: str = "fake",
    vendor: str = "z2mify",
    exposes: Sequence[Any] = (),
) -> Payload:
    return {
        "model": model,
        "vendor": vendor,
        "description": f"{vendor} {model}",
        "exposes": list(exposes),
    }


def _advertised_actions(device: Mapping[str, Any]) -> set[str]:
    match device:
        case {"definition": {"exposes": list() as exposes}}:
            try:
                roots = parse_exposes(exposes)
            except ValueError:
                return set()
            return {
                feature.key
                for feature in chain.from_iterable(map(keyed, roots))
                if feature.name == "action" and feature.key is not None
            }
        case _:
            return set()


def _topic_matches(topic_filter: str, topic: str) -> bool:
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")
    for index, level in enumerate(filter_levels):
        if level == "#":
            return True
        if index >= len(topic_levels):
            return False
        if level not in ("+", topic_levels[index]):
            return False
    return len(filter_levels) == len(topic_levels)


def _key(name: str, endpoint: str | None) -> str:
    return name if endpoint is None else f"{name}_{endpoint}"


def _encode(payload: object) -> bytes:
    return json.dumps(payload).encode()
