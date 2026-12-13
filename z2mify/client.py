import asyncio
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import TracebackType
from typing import Self

from pydantic import JsonValue

from z2mify.decoder import Decoder
from z2mify.device import Device, DeviceCollection, Group
from z2mify.errors import ConnectionFailed, NotReady, SyncTimeout, Z2MError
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
    Resynced,
)
from z2mify.live import Command, Commander
from z2mify.rooms import RoomResolver
from z2mify.transport import BrokerAddress, Message, MqttTransport, Session, Transport

logger = logging.getLogger(__name__)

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
        ready_timeout: float | None = 10.0,
        rooms: RoomResolver | None = None,
        command_timeout: float = 5.0,
        sync_timeout: float = 5.0,
        reconnect_backoff: tuple[float, float] = (1.0, 30.0),
        transport: Transport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Configure the client; nothing connects until `connect()`.

        `url` may carry credentials (`mqtt://user:pass@host`); `username` and
        `password` override them. `mqtts://` connects with TLS. `transport`
        replaces the MQTT connection, e.g. with `FakeZ2M` in tests. `clock`
        stamps events and state updates (default: the current UTC time).
        With `ready_timeout=None`, `connect()` waits as long as it takes and
        retries an unreachable broker.
        """
        self.base_topic = base_topic.rstrip("/")
        self.client_id = (
            client_id if client_id is not None else f"z2mify-{secrets.token_hex(4)}"
        )
        self.ready_timeout = ready_timeout
        self._command_timeout = command_timeout
        self._sync_timeout = sync_timeout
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
        self._clock = clock if clock is not None else _now
        self._decoder = Decoder(base_topic=self.base_topic, rooms=rooms, commander=self)
        self._bus = EventBus(groups=self._decoder.find_group)
        self._session: Session | None = None
        self._task: asyncio.Task[None] | None = None
        self._first_session: asyncio.Future[None] | None = None
        self._loaded = asyncio.Event()
        self._settled = asyncio.Event()
        self._replay_marker: bytes | None = None
        self._resyncing = False
        self._echo_received = False
        self._sync_topic = f"z2mify/sync/{self.client_id}"
        self._pending_syncs: dict[bytes, _SyncPoint] = {}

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
    def bridge_online(self) -> bool | None:
        """Whether Zigbee2MQTT itself is running; `None` while unknown.

        It is unknown until Zigbee2MQTT reported and while the broker is
        unreachable. `connected` is about the broker. Zigbee2MQTT can stop
        while the broker stays up; then no reports arrive and cached values
        grow old.
        """
        return self._decoder.bridge_online

    @property
    def command_timeout(self) -> float:
        return self._command_timeout

    async def connect(self) -> None:
        """Connect and wait for the device registry.

        Raises `ConnectionFailed` when the broker is unreachable and
        `NotReady` when Zigbee2MQTT does not publish `bridge/devices` within
        `ready_timeout`. With `ready_timeout=None` it raises neither and retries
        until both are there. After the first connection, the client reconnects
        on its own with exponential backoff.
        """
        if self._task is not None:
            raise Z2MError(
                "Already connected; create a new Z2M for a second connection"
            )
        loop = asyncio.get_running_loop()
        self._loaded = asyncio.Event()
        self._settled = asyncio.Event()
        self._resyncing = False
        self._decoder.reset_readiness()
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
            async with asyncio.timeout(min(_SETTLE_SECONDS, self._sync_timeout)):
                await self._settled.wait()
        except TimeoutError:
            if self._echo_received:
                logger.debug("Retained messages did not settle; continuing")
            else:
                logger.warning(
                    "The broker has not echoed a message on %s. This client needs "
                    "permission to publish and subscribe to it; without the echo "
                    "sync() times out and Resynced follows %g s after a reconnect",
                    self._sync_topic,
                    self._sync_timeout,
                )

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
        self._decoder.forget_bridge_state()
        self._bus.close()

    @property
    def devices(self) -> DeviceCollection:
        return self._decoder.devices

    def device(self, name: str | None = None, *, ieee: str | None = None) -> Device:
        """Look a device up by friendly name or by IEEE address.

        Raises `DeviceNotFound` for unknown devices.
        """
        return self._decoder.device(name, ieee=ieee)

    @property
    def groups(self) -> list[Group]:
        return self._decoder.groups

    def group(self, name: str) -> Group:
        return self._decoder.group(name)

    def rooms(self) -> list[str]:
        return self._decoder.rooms()

    def events(
        self,
        *kinds: Kind,
        device: str | Device | None = None,
        room: str | None = None,
        group: str | Group | None = None,
        feature: str | None = None,
        event: type[Event] | tuple[type[Event], ...] | None = None,
        maxsize: int = 1000,
    ) -> EventStream:
        """Stream events, filtered on the way in.

        Positional filters are capability classes (only `ValueChanged` for
        them) or event classes. All filters combine with AND. `feature=`
        selects reports containing that MQTT property, including repeated
        values. Together with `ValueChanged` or a capability class it selects
        the changes of capabilities reading that property, and with `Action`
        the gestures it reports.
        """
        event_filter = EventFilter.build(
            kinds,
            device=device,
            room=room,
            group=group,
            feature=feature,
            event=event,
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
        feature: str | None = None,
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
            feature=feature,
        )
        return self._bus.subscribe(event_filter, handler)

    async def sync(self) -> None:
        """Wait for earlier messages in this session to reach synchronous handlers.

        This takes one broker round trip. The boundary is the echoed marker
        in the incoming stream. Async handlers and consumers may still be busy.
        Raises `ConnectionFailed` without a session or on disconnect, and
        `SyncTimeout` if the round trip exceeds `sync_timeout` seconds.
        """
        session = self._session
        if session is None:
            raise ConnectionFailed("Not connected to the MQTT broker")
        point = _SyncPoint(session, self._sync_topic)
        self._pending_syncs[point.marker] = point
        try:
            await point.wait(self._sync_timeout)
        finally:
            self._pending_syncs.pop(point.marker, None)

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
                    was_up = True
                    delay = self._backoff[0]
                    await self._listen(session, first)
                raise ConnectionFailed("The broker closed the connection")
            except Exception as error:
                # Anything that ends a session (including TLS or socket errors
                # aiomqtt does not wrap) is a connection failure to retry.
                if not isinstance(error, ConnectionFailed):
                    logger.exception("MQTT session failed unexpectedly")
                    error = ConnectionFailed(f"MQTT session failed: {error!r}")
                if not first.done():
                    if self.ready_timeout is not None:
                        first.set_exception(error)
                        return
                    logger.warning("Waiting for the MQTT broker: %s", error)
                elif was_up:
                    logger.warning("Lost the MQTT connection: %s", error)
                    self._decoder.forget_bridge_state()
                    self._publish([ConnectionLost(at=self._clock(), reason=str(error))])
                else:
                    logger.debug("Reconnect failed: %s", error)
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay)

    async def _listen(self, session: Session, first: asyncio.Future[None]) -> None:
        self._replay_marker = secrets.token_bytes(16)
        self._session = session
        try:
            if first.done():
                self._resyncing = True
                self._publish([ConnectionRestored(at=self._clock())])
            else:
                first.set_result(None)
            await self._receive(session, self._replay_marker)
        finally:
            self._session = None
            for point in self._pending_syncs.values():
                point.cancel()
            self._pending_syncs.clear()

    async def _receive(self, session: Session, marker: bytes) -> None:
        # A broker can accept a publish without delivering its echo. A reconnect
        # must either finish replay or start a fresh session with a new marker.
        # A broker that never echoed anything would not echo the next marker
        # either, e.g. for an account that may only read.
        watched = self._resyncing and self._echo_received
        watchdog = asyncio.timeout(self._sync_timeout if watched else None)
        fallback: asyncio.TimerHandle | None = None
        if self._resyncing and not watched:
            fallback = asyncio.get_running_loop().call_later(
                self._sync_timeout, self._finish_replay
            )
        try:
            async with watchdog:
                await session.publish(self._sync_topic, marker)
                async for message in session.messages():
                    self._handle(message)
                    if watchdog.when() is not None and not self._resyncing:
                        watchdog.reschedule(None)
        except TimeoutError as error:
            if not watchdog.expired():
                raise
            raise ConnectionFailed("Timed out waiting for retained replay") from error
        finally:
            if fallback is not None:
                fallback.cancel()

    def _handle(self, message: Message) -> None:
        if message.topic == self._sync_topic:
            if message.retain:
                return
            if point := self._pending_syncs.get(message.payload):
                self._echo_received = True
                point.echoed.set()
                return
            # Only this session's own echo marks the end of its retained burst.
            if message.payload != self._replay_marker:
                return
            self._echo_received = True
            self._finish_replay()
        else:
            events = self._decoder.feed(
                message.topic,
                message.payload,
                at=self._clock(),
                retained=message.retain,
            )
            self._publish(events)
        decoder = self._decoder
        if decoder.devices_loaded:
            self._loaded.set()
            if decoder.groups_loaded and self._replay_marker is None:
                self._settled.set()

    def _finish_replay(self) -> None:
        self._replay_marker = None
        if self._resyncing:
            self._resyncing = False
            self._publish([Resynced(at=self._clock())])

    def _publish(self, events: list[AnyEvent]) -> None:
        if events:
            self._bus.publish(events)


class _SyncPoint:
    def __init__(self, session: Session, topic: str) -> None:
        self.marker = secrets.token_bytes(16)
        self.echoed = asyncio.Event()
        self._task = asyncio.create_task(self._round_trip(session, topic))

    async def wait(self, seconds: float) -> None:
        # A disconnect can interrupt publish itself. Waiting separately keeps
        # cancellation of the caller distinct from cancellation by the session.
        try:
            done, _ = await asyncio.wait({self._task}, timeout=seconds)
            if not done:
                raise SyncTimeout(f"No sync echo within {seconds:g} s")
        except (asyncio.CancelledError, SyncTimeout):
            self.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            raise
        if self._task.cancelled():
            raise ConnectionFailed("MQTT session ended during sync")
        self._task.result()

    def cancel(self) -> None:
        self._task.cancel()

    async def _round_trip(self, session: Session, topic: str) -> None:
        await session.publish(topic, self.marker)
        await self.echoed.wait()


def _now() -> datetime:
    return datetime.now(UTC)
