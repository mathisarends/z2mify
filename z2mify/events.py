import asyncio
import inspect
import logging
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, SerializeAsAny

from z2mify.capabilities import Capability
from z2mify.device import Device, Group

logger = logging.getLogger(__name__)


class Event(BaseModel):
    model_config = ConfigDict(frozen=True)

    at: datetime


class ValueChanged[T](Event):
    """A capability value changed (or was reported, with `include_unchanged`)."""

    device: Device
    capability: SerializeAsAny[Capability]
    old: T | None
    new: T | None


class AvailabilityChanged(Event):
    device: Device
    available: bool | None


class DeviceAdded(Event):
    device: Device


class DeviceRemoved(Event):
    device: Device


class DeviceRenamed(Event):
    device: Device
    old_name: str


class ConnectionLost(Event):
    pass


class ConnectionRestored(Event):
    pass


type Handler = Callable[[Event], Awaitable[None] | None]
type Kind = type[Capability] | type[Event]
type GroupLookup = Callable[[str], Group | None]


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
    include_unchanged: bool = False

    @classmethod
    def build(
        cls,
        kinds: Iterable[Kind],
        *,
        device: str | Device | None = None,
        room: str | None = None,
        group: str | Group | None = None,
        event: type[Event] | tuple[type[Event], ...] | None = None,
        include_unchanged: bool = False,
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
        return cls(
            capabilities=tuple(capabilities),
            events=tuple(events),
            device=device,
            room=room,
            group=group,
            include_unchanged=include_unchanged,
        )

    def matches(self, event: Event, groups: GroupLookup) -> bool:
        if self.events and not isinstance(event, self.events):
            return False
        if isinstance(event, ValueChanged):
            if not self.include_unchanged and event.old == event.new:
                return False
            if self.capabilities and not isinstance(
                event.capability, self.capabilities
            ):
                return False
        elif self.capabilities:
            return False
        if self.device is None and self.room is None and self.group is None:
            return True
        device: Device | None = getattr(event, "device", None)
        return device is not None and self._matches_device(device, groups)

    def _matches_device(self, device: Device, groups: GroupLookup) -> bool:
        if isinstance(self.device, Device) and device.ieee != self.device.ieee:
            return False
        if isinstance(self.device, str) and self.device not in (
            device.name,
            device.ieee,
        ):
            return False
        if self.room is not None and device.room != self.room:
            return False
        if self.group is None:
            return True
        group = self.group if isinstance(self.group, Group) else groups(self.group)
        return group is not None and device.ieee in group.member_ieees


class EventStream:
    """An async iterator over events, with its own bounded queue.

    On overflow the oldest events are dropped, so a slow consumer never blocks
    the client. The stream ends when the client closes or `close()` is called.
    """

    def __init__(self, event_filter: EventFilter, maxsize: int) -> None:
        self.filter = event_filter
        self._queue: deque[Event] = deque()
        self._maxsize = maxsize
        self._ready = asyncio.Event()
        self._closed = False
        self.dropped = 0

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Event:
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

    def put(self, event: Event) -> None:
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

    def publish(self, events: Iterable[Event]) -> None:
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

    def _call(self, handler: Handler, event: Event) -> None:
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
