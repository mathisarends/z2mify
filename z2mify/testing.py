"""Test helpers: an in-memory broker that behaves like Zigbee2MQTT.

```python
fake = FakeZ2M()
fake.add_device("buero/klima", exposes=[numeric("temperature", unit="°C")])
async with fake.client() as z2m:
    await fake.report("buero/klima", {"temperature": 21.5})
    assert z2m.device("buero/klima").temperature.value == 21.5
```

The fake keeps retained messages, answers `/set` by merging the payload into
the device state and publishing it (like a device that obeys), and answers
`/get` with the current state. Like Zigbee2MQTT it reports itself online on
the retained `bridge/state` unless `publish_registry` is false.
"""

import asyncio
import json
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from typing import Any, NamedTuple

from z2mify.client import Z2M
from z2mify.errors import ConnectionFailed
from z2mify.exposes import Access, keyed, parse_exposes
from z2mify.transport import Message, Session, Transport

type Payload = dict[str, Any]

_READ = int(Access.PUBLISHED)
_READ_WRITE = int(Access.PUBLISHED | Access.SETTABLE | Access.GETTABLE)


class RecordedCommand(NamedTuple):
    """A command a client published; compares like `(name, command, payload)`."""

    name: str
    command: str
    """`"set"` or `"get"`."""
    payload: Payload


class FakeZ2M(Transport):
    """A Zigbee2MQTT bridge and MQTT broker in memory.

    Pass it as `transport=` to `Z2M`, or use `client()`.
    """

    def __init__(
        self,
        *,
        base_topic: str = "zigbee2mqtt",
        devices: Iterable[Payload] = (),
        groups: Iterable[Payload] = (),
        publish_registry: bool = True,
        respond_to_commands: bool = True,
        cache_state: bool = True,
    ) -> None:
        self.base_topic = base_topic
        self.respond_to_commands = respond_to_commands
        self._cache_state = cache_state
        self.online = True
        """When false, new connections fail with `ConnectionFailed`."""
        self.commands: list[RecordedCommand] = []
        """Every `/set` and `/get` a client published, in order."""
        self._devices: list[Payload] = [dict(d) for d in devices]
        self._groups: list[Payload] = [dict(g) for g in groups]
        self._states: dict[str, Payload] = {}
        self._retained: dict[str, bytes] = {}
        self._sessions: set[_FakeSession] = set()
        self._publish_registry = publish_registry
        self._publish_startup()

    def client(self, **options: Any) -> Z2M:
        """A `Z2M` connected to this fake, with short timeouts for tests."""
        options.setdefault("ready_timeout", 2.0)
        options.setdefault("reconnect_backoff", (0.01, 0.05))
        return Z2M(base_topic=self.base_topic, transport=self, **options)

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
        exposes: Sequence[Payload] = (),
        ieee: str | None = None,
        model: str = "fake",
        vendor: str = "z2mify",
        type: str = "EndDevice",
        power_source: str = "Battery",
        **entry: Any,
    ) -> str:
        """Add a device to `bridge/devices` and return its IEEE address."""
        ieee = ieee or f"0x{secrets.token_hex(8)}"
        self._devices.append(
            {
                "ieee_address": ieee,
                "friendly_name": name,
                "type": type,
                "power_source": power_source,
                "supported": True,
                "disabled": False,
                "interview_completed": True,
                "definition": _definition(model, vendor, exposes),
                **entry,
            }
        )
        self._publish_devices()
        return ieee

    def update_device(
        self, name: str, *, exposes: Sequence[Payload] | None = None, **entry: Any
    ) -> None:
        """Change a device's `bridge/devices` entry, e.g. when its interview ends."""
        for device in self._devices:
            if device["friendly_name"] == name:
                if exposes is not None:
                    definition = device.get("definition") or _definition()
                    device["definition"] = {**definition, "exposes": list(exposes)}
                device.update(entry)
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
        """Add a group of the devices with the given friendly names."""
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
        """The device state the fake has published so far."""
        return dict(self._states.get(name, {}))

    async def report(self, name: str, payload: Payload, *, retain: bool = True) -> None:
        """Publish a (partial) state report from a device, like Zigbee2MQTT."""
        state = self._states.setdefault(name, {})
        state.update(payload)
        topic = f"{self.base_topic}/{name}"
        self.publish(
            topic, _encode(state if self._cache_state else payload), retain=retain
        )
        # Zigbee2MQTT excludes transient action fields from its state cache.
        actions = self._action_keys.get(name, set())
        for key in payload:
            if key == "action" or key.startswith("action_") or key in actions:
                state.pop(key, None)
        await self.settle()

    async def set_availability(self, name: str, *, online: bool) -> None:
        payload = {"state": "online" if online else "offline"}
        self.publish(
            f"{self.base_topic}/{name}/availability", _encode(payload), retain=True
        )
        await self.settle()

    async def set_bridge_state(self, *, online: bool) -> None:
        """Report Zigbee2MQTT itself as started or stopped."""
        self._publish_bridge_state(online=online)
        await self.settle()

    async def drop_connections(self) -> None:
        """Close every client session, as if the broker went away."""
        for session in list(self._sessions):
            session.close()
        await self.settle()

    async def settle(self) -> None:
        """Wait until every connected client has processed its messages."""
        for _ in range(1000):
            await asyncio.sleep(0)
            if not any(s.pending for s in self._sessions):
                break
        for _ in range(3):
            await asyncio.sleep(0)

    def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        """Publish a raw message to every subscribed client."""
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
            # Zigbee2MQTT lower-cases `state` commands before comparing them.
            if isinstance(value, str) and value.upper() == "TOGGLE":
                value = "OFF" if state.get(key) == "ON" else "ON"
            # A stopped cover reports where it stands; `STOP` is only a command.
            if value == "STOP" and key.startswith("state"):
                value = state.get(key, "OPEN")
            if isinstance(value, dict) and isinstance(state.get(key), dict):
                value = {**state[key], **value}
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
        self.publish(f"{self.base_topic}/bridge/state", _encode(payload), retain=True)

    def _publish_devices(self) -> None:
        self._action_keys = {
            name: _advertised_actions(device)
            for device in self._devices
            if isinstance(name := device.get("friendly_name"), str)
        }
        if self._publish_registry:
            self.publish(
                f"{self.base_topic}/bridge/devices", _encode(self._devices), retain=True
            )

    def _publish_groups(self) -> None:
        if self._publish_registry:
            self.publish(
                f"{self.base_topic}/bridge/groups", _encode(self._groups), retain=True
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
    # smelt: ignore[modeling/anonymous-tuple-record] -- Callers pass a plain pair.
    color_temp: tuple[int, int] | None = (153, 500),
    color: bool = False,
) -> Payload:
    """A light expose; `color_temp` is the mired range."""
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
    return {"type": "light", "features": features}


def numeric(
    name: str,
    *,
    unit: str | None = None,
    access: int = _READ,
    value_min: float | None = None,
    value_max: float | None = None,
    endpoint: str | None = None,
) -> Payload:
    """A numeric expose, e.g. `numeric("temperature", unit="°C")`."""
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
    """A binary expose, e.g. `binary("occupancy")`."""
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
) -> Payload:
    """A switch expose with an ON/OFF `state`, optionally per endpoint."""
    state = {
        "type": "binary",
        "name": "state",
        "property": _key("state", endpoint),
        "access": _READ_WRITE,
        "value_on": "ON",
        "value_off": "OFF",
        "value_toggle": "TOGGLE",
    }
    if endpoint is not None:
        state["endpoint"] = endpoint
        return {"type": "switch", "endpoint": endpoint, "features": [state]}
    return {"type": "switch", "features": [state]}


def _definition(
    model: str = "fake", vendor: str = "z2mify", exposes: Sequence[Payload] = ()
) -> Payload:
    return {
        "model": model,
        "vendor": vendor,
        "description": f"{vendor} {model}",
        "exposes": list(exposes),
    }


def _advertised_actions(device: Payload) -> set[str]:
    match device:
        case {"definition": {"exposes": list() as exposes}}:
            try:
                roots = parse_exposes(exposes)
            except ValueError:
                # Malformed test fixtures must still reach the client for validation.
                return set()
            return {
                feature.key
                for root in roots
                for feature in keyed(root)
                if feature.name == "action" and feature.key is not None
            }
        case _:
            return set()


def _topic_matches(topic_filter: str, topic: str) -> bool:
    """MQTT topic filter matching with `+` and `#` wildcards."""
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
