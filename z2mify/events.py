import asyncio
import inspect
import logging
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import TracebackType
from typing import Annotated, Any, Literal, Protocol, Self, overload

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ModelWrapValidatorHandler,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)

from z2mify.capabilities import (
    AnyCapability,
    Battery,
    BinarySensor,
    Capability,
    Climate,
    ClimateState,
    Cover,
    CoverState,
    Fan,
    FanState,
    Light,
    LightState,
    LinkQuality,
    Lock,
    LockState,
    NumericSensor,
    PowerMeter,
    PowerReading,
)
from z2mify.device import Device, DeviceState, Group, identifies
from z2mify.live import LiveEntity

logger = logging.getLogger(__name__)


class EventType(StrEnum):
    STATE_REPORTED = "state_reported"
    ACTION = "action"
    VALUE_CHANGED = "value_changed"
    AVAILABILITY_CHANGED = "availability_changed"
    DEVICE_ADDED = "device_added"
    DEVICE_REMOVED = "device_removed"
    DEVICE_RENAMED = "device_renamed"
    DEVICE_UPDATED = "device_updated"
    CONNECTION_LOST = "connection_lost"
    CONNECTION_RESTORED = "connection_restored"
    BRIDGE_STATE_CHANGED = "bridge_state_changed"
    RESYNCED = "resynced"
    MESSAGE_SKIPPED = "message_skipped"


class Event(BaseModel):
    """What every event has: its `type` and when it happened."""

    model_config = ConfigDict(frozen=True)

    type: EventType
    at: datetime


class _DeviceEvent(Event):
    device: Device
    """The device now: it reads current state and sends commands."""
    device_state: DeviceState = Field(
        default_factory=lambda data: _state_of(data.get("device")), repr=False
    )
    """The device's state right after the event, kept when it is queued."""

    @model_validator(mode="wrap")
    @classmethod
    def _restore_state(
        cls, data: Any, validate: ModelWrapValidatorHandler[Self]
    ) -> Self:
        event = validate(data)
        if (
            isinstance(data, dict)
            and isinstance(data.get("device"), dict)
            and "device_state" in data
        ):
            return event.model_copy(update=event._snapshot_fields())
        return event

    @model_serializer(mode="wrap")
    # An unannotated return preserves Pydantic's generated serialization schema.
    def _serialize_state(self, serialize: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        return serialize(self.model_copy(update=self._snapshot_fields()))

    def _snapshot_fields(self) -> dict[str, Any]:
        state = self.device_state
        live = LiveEntity(self.device.name)
        live.values.update(state.raw)
        live.updated_at.update(state.updated_at)
        live.available = state.available
        live.last_seen = state.last_seen
        device = self.device.model_copy(
            update={
                "capabilities": tuple(
                    c.model_copy().bound(live) for c in self.device.capabilities
                ),
                "raw_features": tuple(
                    c.model_copy().bound(live) for c in self.device.raw_features
                ),
            }
        )
        device._live = live
        updates: dict[str, Any] = {"device": device}
        if isinstance(self, ValueChanged):
            updates["capability"] = self.capability.model_copy().bound(live)
        return updates


class _Valued[T](Protocol):
    @property
    def value(self) -> T:
        """The capability's typed value."""


# An alias, because inside an event class `type` names the discriminator field.
type _Kind[C] = type[C]
type _Sensor = BinarySensor | NumericSensor


class StateReported(_DeviceEvent):
    """One state message from a device, emitted before its `ValueChanged` events.

    Zigbee2MQTT publishes the device's whole cached state by default
    (`advanced.cache_state`), so `payload` usually repeats older values as
    well; `changed` names the capabilities whose value this message changed.
    """

    __match_args__ = ("device", "payload")

    type: Literal[EventType.STATE_REPORTED] = EventType.STATE_REPORTED
    payload: dict[str, JsonValue]
    """The message as Zigbee2MQTT published it."""
    changed: tuple[str, ...] = ()
    """Names of the capabilities whose value changed, e.g. `switch_l1`."""
    retained: bool = False
    """From a retained message the broker replayed on (re)connect: possibly old."""

    def contains(self, kind: _Kind[_Sensor], endpoint: str | None = None) -> bool:
        """Whether this sensor's key is present, even with an invalid value."""
        return self._reported_sensor(kind, endpoint) is not None

    def value_updated_at(
        self, kind: _Kind[_Sensor], endpoint: str | None = None
    ) -> datetime | None:
        """Last report for the merged value at this event, even on partial updates.

        Uses Zigbee2MQTT's last_seen when present, otherwise reception time.
        A cached or retained report cannot establish measurement freshness.
        """
        if not self.device.has(kind, endpoint):
            return None
        return self.device_state.updated_at.get(self.device.get(kind, endpoint).key)

    @overload
    def reading(
        self, kind: _Kind[BinarySensor], endpoint: str | None = None
    ) -> bool | None: ...
    @overload
    def reading(
        self, kind: _Kind[Battery | LinkQuality], endpoint: str | None = None
    ) -> int | None: ...
    @overload
    def reading(
        self, kind: _Kind[NumericSensor], endpoint: str | None = None
    ) -> int | float | None: ...
    def reading(
        self, kind: _Kind[_Sensor], endpoint: str | None = None
    ) -> bool | int | float | None:
        """The binary or numeric sensor reading in this payload, including repeats.

        Returns `None` for missing or invalid readings. Use `contains` to tell
        whether the key was present.
        """
        sensor = self._reported_sensor(kind, endpoint)
        if sensor is None:
            return None
        return self._snapshot(sensor, self.payload).value

    def value[T](
        self, kind: _Kind[_Valued[T]], endpoint: str | None = None
    ) -> T | None:
        """The typed value of the device's `kind` capability after this message.

        `None` when the device has no such capability or no value for it yet.
        """
        if not issubclass(kind, Capability):
            raise TypeError(f"Expected a capability class, got {kind!r}")
        capability_kind: type[Capability] = kind
        if not self.device.has(capability_kind, endpoint):
            return None
        capability = self.device.get(capability_kind, endpoint)
        value: T = self._snapshot(capability, self.device_state.raw).value
        return value

    def _reported_sensor(
        self, kind: _Kind[_Sensor], endpoint: str | None
    ) -> _Sensor | None:
        if not issubclass(kind, BinarySensor | NumericSensor):
            raise TypeError(f"Expected a binary or numeric sensor class, got {kind!r}")
        if not self.device.has(kind, endpoint):
            return None
        sensor = self.device.get(kind, endpoint)
        return sensor if sensor.key in self.payload else None

    def _snapshot[C: Capability](self, capability: C, raw: dict[str, JsonValue]) -> C:
        snapshot = LiveEntity(self.device.name)
        snapshot.values.update(raw)
        return capability.model_copy().bound(snapshot)


class Action(_DeviceEvent):
    """One live button, remote or dial action, including consecutive repeats."""

    __match_args__ = ("device", "action")

    type: Literal[EventType.ACTION] = EventType.ACTION
    action: str
    key: str = "action"
    endpoint: str | None = None
    payload: dict[str, JsonValue]
    """Only this report's fields, including any action-specific parameters."""


_READING_MODELS: dict[type[Capability], type[BaseModel]] = {
    Light: LightState,
    PowerMeter: PowerReading,
    Climate: ClimateState,
    Cover: CoverState,
    Fan: FanState,
    Lock: LockState,
}


class ValueChanged[T](_DeviceEvent):
    """A capability value changed.

    One message gives one `ValueChanged` per capability whose value it changed,
    after the `StateReported` for the whole message.
    """

    __match_args__ = ("device", "capability", "old", "new")

    type: Literal[EventType.VALUE_CHANGED] = EventType.VALUE_CHANGED
    capability: AnyCapability
    old: T | None
    new: T | None
    retained: bool = False
    """From a retained message the broker replayed on (re)connect: possibly old."""

    @field_validator("old", "new", mode="before")
    @classmethod
    def _restore_reading(cls, value: Any, info: ValidationInfo) -> Any:
        capability = info.data.get("capability")
        if not isinstance(value, dict) or not isinstance(capability, Capability):
            return value
        model = _READING_MODELS.get(type(capability))
        return model.model_validate(value) if model is not None else value


class AvailabilityChanged(_DeviceEvent):
    __match_args__ = ("device", "available")

    type: Literal[EventType.AVAILABILITY_CHANGED] = EventType.AVAILABILITY_CHANGED
    available: bool | None
    retained: bool = False
    """From a retained message the broker replayed on (re)connect."""


class DeviceAdded(_DeviceEvent):
    __match_args__ = ("device",)

    type: Literal[EventType.DEVICE_ADDED] = EventType.DEVICE_ADDED


class DeviceRemoved(_DeviceEvent):
    __match_args__ = ("device",)

    type: Literal[EventType.DEVICE_REMOVED] = EventType.DEVICE_REMOVED


class DeviceRenamed(_DeviceEvent):
    __match_args__ = ("device", "old_name")

    type: Literal[EventType.DEVICE_RENAMED] = EventType.DEVICE_RENAMED
    old_name: str


class DeviceUpdated(_DeviceEvent):
    """What Zigbee2MQTT says about a known device changed, other than its name.

    A device that joins is added before its interview finishes, so its
    capabilities often arrive with this event. `device` carries them; a
    `Device` from before the event keeps its old ones.
    """

    __match_args__ = ("device",)

    type: Literal[EventType.DEVICE_UPDATED] = EventType.DEVICE_UPDATED


class ConnectionLost(Event):
    """The broker connection dropped; `reason` is the error that ended it."""

    __match_args__ = ("at", "reason")

    type: Literal[EventType.CONNECTION_LOST] = EventType.CONNECTION_LOST
    reason: str


class ConnectionRestored(Event):
    __match_args__ = ("at",)

    type: Literal[EventType.CONNECTION_RESTORED] = EventType.CONNECTION_RESTORED


class Resynced(Event):
    """The broker replayed every retained message after a reconnect.

    Between `ConnectionRestored` and this event, devices, state, availability
    and `bridge_online` may still show the state from before the outage.
    """

    __match_args__ = ("at",)

    type: Literal[EventType.RESYNCED] = EventType.RESYNCED


class BridgeStateChanged(Event):
    """Zigbee2MQTT itself went online or offline, while the broker may stay up.

    While it is offline no device reports arrive, but cached values and device
    availability keep their last state. Zigbee2MQTT publishes device
    availability again when it starts, not when it only reconnects to the
    broker.
    """

    __match_args__ = ("online",)

    type: Literal[EventType.BRIDGE_STATE_CHANGED] = EventType.BRIDGE_STATE_CHANGED
    online: bool


class MessageSkipped(Event):
    """A message, or one entry in it, was malformed and left out.

    The rest of a `bridge/devices` or `bridge/groups` message still counts;
    each device, group or expose left out gives one event.
    """

    __match_args__ = ("topic", "error")

    type: Literal[EventType.MESSAGE_SKIPPED] = EventType.MESSAGE_SKIPPED
    topic: str
    error: str
    retained: bool = False
    """From a retained message, which the broker replays on every (re)connect."""


type AnyEvent = Annotated[
    StateReported
    | Action
    # The bare class, not ValueChanged[Any]: events are created unparametrised
    # and pydantic treats ValueChanged[Any] as a distinct subclass.
    | ValueChanged  # type: ignore[type-arg]
    | AvailabilityChanged
    | DeviceAdded
    | DeviceRemoved
    | DeviceRenamed
    | DeviceUpdated
    | ConnectionLost
    | ConnectionRestored
    | Resynced
    | BridgeStateChanged
    | MessageSkipped,
    Field(discriminator="type"),
]
"""Any event, discriminated on its `type`.

Streams yield `AnyEvent`, so `match` narrows each case for type checkers:

```python
match event:
    case ValueChanged(device, Temperature(), old, new): ...
    case AvailabilityChanged(device, available): ...
    case ConnectionLost() | ConnectionRestored() | Resynced(): ...
```
"""


def _state_of(device: object) -> DeviceState:
    if isinstance(device, Device):
        return device.state
    return DeviceState(raw={}, values={}, updated_at={}, available=None, last_seen=None)


type Handler = Callable[[AnyEvent], Awaitable[None] | None]
type Kind = type[Capability] | type[Event]
type GroupLookup = Callable[[str], Group | None]

# The events `feature=` can select: those about a single MQTT property.
_PROPERTY_EVENTS = (StateReported, ValueChanged, Action)


@dataclass(frozen=True)
class EventFilter:
    """Filters that all have to match (AND).

    An event without the filtered attribute never matches: with a `device=`
    filter, `ConnectionLost` is not delivered.
    """

    capabilities: tuple[type[Capability], ...] = ()
    events: tuple[type[Event], ...] = ()
    device: str | Device | None = None
    room: str | None = None
    group: str | Group | None = None
    feature: str | None = None

    @classmethod
    def build(
        cls,
        kinds: Iterable[Kind],
        *,
        device: str | Device | None = None,
        room: str | None = None,
        group: str | Group | None = None,
        feature: str | None = None,
        event: type[Event] | tuple[type[Event], ...] | None = None,
    ) -> "EventFilter":
        capabilities: list[type[Capability]] = []
        events: list[type[Event]] = []
        for kind in kinds:
            if issubclass(kind, Capability):
                capabilities.append(kind)
            elif issubclass(kind, Event):
                events.append(kind)
            else:
                raise TypeError(f"Cannot filter on {kind!r}")
        if isinstance(event, tuple):
            events.extend(event)
        elif event is not None:
            events.append(event)
        if feature is not None:
            if not capabilities and not events:
                events.append(StateReported)
            if events and not any(
                issubclass(kind, tuple(events)) for kind in _PROPERTY_EVENTS
            ):
                names = ", ".join(kind.__name__ for kind in _PROPERTY_EVENTS)
                raise ValueError(f"feature= selects {names} events only")
        return cls(
            capabilities=tuple(capabilities),
            events=tuple(events),
            device=device,
            room=room,
            group=group,
            feature=feature,
        )

    def matches(self, event: AnyEvent, groups: GroupLookup) -> bool:
        if self.feature is not None and not _concerns(event, self.feature):
            return False
        if self.events and not isinstance(event, self.events):
            return False
        match event:
            case ValueChanged(capability=capability):
                if self.capabilities and not isinstance(capability, self.capabilities):
                    return False
            case _ if self.capabilities:
                return False
        match event:
            case (
                ConnectionLost()
                | ConnectionRestored()
                | Resynced()
                | BridgeStateChanged()
                | MessageSkipped()
            ):
                return self.device is None and self.room is None and self.group is None
            case _:
                return self._matches_device(event.device, groups)

    def _matches_device(self, device: Device, groups: GroupLookup) -> bool:
        if self.device is None and self.room is None and self.group is None:
            return True
        if isinstance(self.device, Device) and device.ieee != self.device.ieee:
            return False
        if isinstance(self.device, str) and not identifies(self.device, device):
            return False
        if self.room is not None and device.room != self.room:
            return False
        if self.group is None:
            return True
        group = self.group if isinstance(self.group, Group) else groups(self.group)
        return group is not None and device.ieee in group.member_ieees


def _concerns(event: AnyEvent, key: str) -> bool:
    match event:
        case StateReported(payload=payload):
            return key in payload
        case ValueChanged(capability=capability):
            return key in capability.keys
        case Action(key=action_key):
            return action_key == key
        case _:
            return False


class EventStream:
    """An async iterator over events, with its own bounded queue.

    On overflow the oldest events are dropped, so a slow consumer never blocks
    the client. The stream ends when the client closes or `close()` is called.
    """

    def __init__(self, event_filter: EventFilter, maxsize: int) -> None:
        self.filter = event_filter
        self._queue: deque[AnyEvent] = deque()
        self._maxsize = maxsize
        self._ready = asyncio.Event()
        self._closed = False
        self.dropped = 0

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> AnyEvent:
        while not self._queue:
            if self._closed:
                raise StopAsyncIteration
            self._ready.clear()
            await self._ready.wait()
        return self._queue.popleft()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._ready.set()

    def put(self, event: AnyEvent) -> None:
        if self._closed:
            return
        if len(self._queue) >= self._maxsize:
            self._queue.popleft()
            self.dropped += 1
            if self.dropped == 1 or self.dropped % self._maxsize == 0:
                logger.warning(
                    "Event subscriber is too slow; dropped %d events so far",
                    self.dropped,
                )
        self._queue.append(event)
        self._ready.set()


class EventBus:
    def __init__(self, groups: GroupLookup) -> None:
        self._groups = groups
        self._streams: weakref.WeakSet[EventStream] = weakref.WeakSet()
        self._handlers: list[tuple[EventFilter, Handler]] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    def stream(self, event_filter: EventFilter, maxsize: int) -> EventStream:
        stream = EventStream(event_filter, maxsize)
        self._streams.add(stream)
        return stream

    def subscribe(
        self, event_filter: EventFilter, handler: Handler
    ) -> Callable[[], None]:
        entry = (event_filter, handler)
        self._handlers.append(entry)

        def unsubscribe() -> None:
            if entry in self._handlers:
                self._handlers.remove(entry)

        return unsubscribe

    def publish(self, events: Iterable[AnyEvent]) -> None:
        for event in events:
            for stream in list(self._streams):
                if stream.filter.matches(event, self._groups):
                    stream.put(event)
            for event_filter, handler in list(self._handlers):
                if event_filter.matches(event, self._groups):
                    self._call(handler, event)

    def close(self) -> None:
        for stream in list(self._streams):
            stream.close()
        self._handlers.clear()

    def _call(self, handler: Handler, event: AnyEvent) -> None:
        try:
            result = handler(event)
        except Exception:
            # A failing consumer callback must not stop event delivery.
            logger.exception("Event handler %r failed", handler)
            return
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._tasks.add(task)
            task.add_done_callback(self._handler_done)

    def _handler_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Event handler failed", exc_info=task.exception())
