import asyncio
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Self, get_args

from pydantic import JsonValue

from z2mify.device import Device, DeviceCollection, Group
from z2mify.errors import ConnectionFailed, NotReady, Z2MError
from z2mify.events import (
    AnyEvent,
    ConnectionLost,
    ConnectionRestored,
    Event,
    EventBus,
    EventFilter,
    EventStream,
    Handler,
    Kind,
)
from z2mify.live import Command, Commander
from z2mify.registry import Registry
from z2mify.rooms import RoomResolver
from z2mify.transport import BrokerAddress, Message, MqttTransport, Session, Transport

logger = logging.getLogger(__name__)

_AVAILABILITY_SUFFIX = "/availability"
_COMMANDS: tuple[Command, ...] = get_args(Command.__value__)
# After `bridge/devices` arrives, wait this long at most for `bridge/groups`
# and the end of the retained burst, so callers start with a full cache.
_SETTLE_SECONDS = 2.0


class Z2M(Commander):
    """The single entry point: a connection to one Zigbee2MQTT instance.

    Entering the context connects, subscribes and waits until the device
    registry is loaded, so callers never see an empty client.

    ```python
    async with Z2M("mqtt://homeserver") as z2m:
        print(z2m.device("arbeitszimmer/klima").temperature.value)
    ```
    """

    def __init__(
        self,
        url: str = "mqtt://localhost:1883",
        *,
        base_topic: str = "zigbee2mqtt",
        username: str | None = None,
        password: str | None = None,
        client_id: str | None = None,
        ready_timeout: float = 10.0,
        rooms: RoomResolver | None = None,
        command_timeout: float = 5.0,
        reconnect_backoff: tuple[float, float] = (1.0, 30.0),
        transport: Transport | None = None,
    ) -> None:
        """Configure the client; nothing connects until `connect()`.

        `url` may carry credentials (`mqtt://user:pass@host`); `username` and
        `password` override them. `mqtts://` connects with TLS. `transport`
        replaces the MQTT connection, e.g. with `FakeZ2M` in tests.
        """
        self.base_topic = base_topic.rstrip("/")
        self.client_id = (
            client_id if client_id is not None else f"z2mify-{secrets.token_hex(4)}"
        )
        self.ready_timeout = ready_timeout
        self._command_timeout = command_timeout
        self._backoff = reconnect_backoff
        if transport is None:
            address = BrokerAddress.parse(url)
            if username is not None or password is not None:
                address = BrokerAddress(
                    host=address.host,
                    port=address.port,
                    tls=address.tls,
                    username=username if username is not None else address.username,
                    password=password if password is not None else address.password,
                )
            transport = MqttTransport(address, client_id=self.client_id)
        self._transport = transport
        self._registry = Registry(commander=self, rooms=rooms)
        self._bus = EventBus(groups=self._registry.find_group)
        self._session: Session | None = None
        self._task: asyncio.Task[None] | None = None
        self._first_session: asyncio.Future[None] | None = None
        self._loaded = asyncio.Event()
        self._settled = asyncio.Event()
        self._sync_seen = False
        self._sync_topic = f"z2mify/sync/{self.client_id}"

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def connected(self) -> bool:
        return self._session is not None

    @property
    def command_timeout(self) -> float:
        return self._command_timeout

    async def connect(self) -> None:
        """Connect and wait for the device registry.

        Raises `ConnectionFailed` when the broker is unreachable and
        `NotReady` when Zigbee2MQTT does not publish `bridge/devices` within
        `ready_timeout`. After the first connection, the client reconnects on
        its own with exponential backoff.
        """
        if self._task is not None:
            raise Z2MError(
                "Already connected; create a new Z2M for a second connection"
            )
        loop = asyncio.get_running_loop()
        self._loaded = asyncio.Event()
        self._settled = asyncio.Event()
        self._sync_seen = False
        self._registry.reset_readiness()
        self._first_session = loop.create_future()
        self._task = asyncio.create_task(self._run(), name=f"z2mify {self.client_id}")
        try:
            await self._wait_until_ready(self._first_session)
        except BaseException:
            await self.close()
            raise

    async def _wait_until_ready(self, first_session: asyncio.Future[None]) -> None:
        try:
            async with asyncio.timeout(self.ready_timeout):
                await first_session
                await self._loaded.wait()
        except TimeoutError:
            raise NotReady(
                f"Zigbee2MQTT did not publish {self.base_topic}/bridge/devices "
                f"within {self.ready_timeout:g} s; check base_topic"
            ) from None
        try:
            async with asyncio.timeout(_SETTLE_SECONDS):
                await self._settled.wait()
        except TimeoutError:
            logger.debug("Retained messages did not settle; continuing")

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
        self._session = None
        self._bus.close()

    @property
    def devices(self) -> DeviceCollection:
        return self._registry.devices

    def device(self, name: str | None = None, *, ieee: str | None = None) -> Device:
        """Look a device up by friendly name or by IEEE address.

        Raises `DeviceNotFound` for unknown devices.
        """
        return self._registry.device(name, ieee=ieee)

    @property
    def groups(self) -> list[Group]:
        return self._registry.groups

    def group(self, name: str) -> Group:
        return self._registry.group(name)

    def rooms(self) -> list[str]:
        return self._registry.rooms()

    def events(
        self,
        *kinds: Kind,
        device: str | Device | None = None,
        room: str | None = None,
        group: str | Group | None = None,
        event: type[Event] | tuple[type[Event], ...] | None = None,
        include_unchanged: bool = False,
        maxsize: int = 1000,
    ) -> EventStream:
        """Stream events, filtered on the way in.

        Positional filters are capability classes (only `ValueChanged` for
        them) or event classes. All filters combine with AND. Repeated
        identical reports are skipped unless `include_unchanged` is set.
        """
        event_filter = EventFilter.build(
            kinds,
            device=device,
            room=room,
            group=group,
            event=event,
            include_unchanged=include_unchanged,
        )
        return self._bus.stream(event_filter, maxsize)

    def on(
        self,
        kinds: Kind | tuple[Kind, ...] | None,
        handler: Handler,
        *,
        device: str | Device | None = None,
        room: str | None = None,
        group: str | Group | None = None,
        include_unchanged: bool = False,
    ) -> Callable[[], None]:
        """Call `handler` (sync or async) for matching events.

        Returns a function that unsubscribes the handler.
        """
        if kinds is None:
            kinds = ()
        elif not isinstance(kinds, tuple):
            kinds = (kinds,)
        event_filter = EventFilter.build(
            kinds,
            device=device,
            room=room,
            group=group,
            include_unchanged=include_unchanged,
        )
        return self._bus.subscribe(event_filter, handler)

    async def publish_command(
        self, name: str, command: Command, payload: Mapping[str, JsonValue]
    ) -> None:
        session = self._session
        if session is None:
            raise ConnectionFailed("Not connected to the MQTT broker")
        topic = f"{self.base_topic}/{name}/{command}"
        await session.publish(topic, json.dumps(payload).encode())

    async def _run(self) -> None:
        delay, max_delay = self._backoff
        first = self._first_session
        assert first is not None
        while True:
            was_up = False
            try:
                async with self._transport.connect() as session:
                    await session.subscribe(f"{self.base_topic}/#")
                    await session.subscribe(self._sync_topic)
                    self._session = session
                    was_up = True
                    if first.done():
                        self._publish([ConnectionRestored(at=_now())])
                    else:
                        first.set_result(None)
                    delay = self._backoff[0]
                    await session.publish(self._sync_topic, b"")
                    async for message in session.messages():
                        self._handle(message)
                raise ConnectionFailed("The broker closed the connection")
            except Exception as error:
                # Anything that ends a session (including TLS or socket errors
                # aiomqtt does not wrap) is a connection failure to retry.
                if not isinstance(error, ConnectionFailed):
                    logger.exception("MQTT session failed unexpectedly")
                    error = ConnectionFailed(f"MQTT session failed: {error!r}")
                self._session = None
                if not first.done():
                    first.set_exception(error)
                    return
                if was_up:
                    logger.warning("Lost the MQTT connection: %s", error)
                    self._publish([ConnectionLost(at=_now())])
                else:
                    logger.debug("Reconnect failed: %s", error)
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay)

    def _handle(self, message: Message) -> None:
        if message.topic == self._sync_topic:
            self._sync_seen = True
        else:
            self._dispatch(message)
        registry = self._registry
        if registry.devices_loaded:
            self._loaded.set()
            if registry.groups_loaded and self._sync_seen:
                self._settled.set()

    def _dispatch(self, message: Message) -> None:
        relative = message.topic.removeprefix(f"{self.base_topic}/")
        if relative == message.topic or not message.payload:
            return
        try:
            self._publish(self._route(relative, message.payload))
        except ValueError as error:
            logger.warning("Skipping malformed payload on %s: %s", message.topic, error)
        except Exception:
            # Payloads must never take the client down.
            logger.exception("Failed to handle a message on %s", message.topic)

    # One flat branch per kind of Zigbee2MQTT topic, checked in priority order.
    def _route(self, relative: str, payload: bytes) -> list[AnyEvent]:  # noqa: PLR0911
        registry, at = self._registry, _now()
        if relative == "bridge/devices":
            return registry.apply_devices(json.loads(payload), at)
        if relative == "bridge/groups":
            return registry.apply_groups(json.loads(payload), at)
        if relative.startswith("bridge/"):
            return []
        if registry.is_known(relative):
            return registry.apply_state(relative, json.loads(payload), at)
        if relative.endswith(_AVAILABILITY_SUFFIX):
            name = relative.removesuffix(_AVAILABILITY_SUFFIX)
            return registry.apply_availability(name, _availability(payload), at)
        if any(
            relative.endswith(f"/{command}") or f"/{command}/" in relative
            for command in _COMMANDS
        ):
            return []
        return registry.apply_state(relative, json.loads(payload), at)

    def _publish(self, events: list[AnyEvent]) -> None:
        if events:
            self._bus.publish(events)


def _availability(payload: bytes) -> Any:
    text = payload.decode()
    try:
        return json.loads(text)
    except ValueError:
        # Zigbee2MQTT before 1.30 published bare `online` / `offline`.
        return text.strip()


def _now() -> datetime:
    return datetime.now(UTC)
