import asyncio
import json
import logging
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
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
from z2mify.live import BridgeTopic, Command, Commander
from z2mify.rooms import RoomResolver
from z2mify.transport import BrokerAddress, Message, MqttTransport, Session, Transport

logger = logging.getLogger(__name__)

_MAX_RETAINED_BURST_SECONDS = 2.0


@dataclass(frozen=True, slots=True, kw_only=True)
class Credentials:
    username: str | None = None
    password: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class Timing:
    ready_timeout_seconds: float | None = 10.0
    command_timeout_seconds: float = 5.0
    sync_timeout_seconds: float = 5.0
    min_reconnect_delay_seconds: float = 1.0
    max_reconnect_delay_seconds: float = 30.0


_DEFAULT_TIMING = Timing()


class Z2M(Commander):
    def __init__(
        self,
        url: str = "mqtt://localhost:1883",
        *,
        base_topic: str = "zigbee2mqtt",
        credentials: Credentials | None = None,
        client_id: str | None = None,
        rooms: RoomResolver | None = None,
        timing: Timing = _DEFAULT_TIMING,
        transport: Transport | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.base_topic = base_topic.rstrip("/")
        self.client_id = _client_id(client_id)
        self.ready_timeout_seconds = timing.ready_timeout_seconds
        self._timing = timing
        if transport is None:
            address = _broker_address(url, credentials)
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
        return self._decoder.bridge_online

    @property
    def command_timeout_seconds(self) -> float:
        return self._timing.command_timeout_seconds

    async def connect(self) -> None:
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
            async with asyncio.timeout(self.ready_timeout_seconds):
                await first_session
                await self._loaded.wait()
        except TimeoutError:
            raise NotReady(
                f"Zigbee2MQTT did not publish {self.base_topic}/{BridgeTopic.DEVICES} "
                f"within {self.ready_timeout_seconds:g} s; check base_topic"
            ) from None
        try:
            async with asyncio.timeout(
                min(_MAX_RETAINED_BURST_SECONDS, self._timing.sync_timeout_seconds)
            ):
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
                    self._timing.sync_timeout_seconds,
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
        session = self._session
        if session is None:
            raise ConnectionFailed("Not connected to the MQTT broker")
        point = _SyncPoint(session, self._sync_topic)
        self._pending_syncs[point.marker] = point
        try:
            await point.wait(self._timing.sync_timeout_seconds)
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
        delay = self._timing.min_reconnect_delay_seconds
        first = self._first_session
        assert first is not None
        while True:
            was_up = False
            try:
                async with self._transport.connect() as session:
                    await session.subscribe(f"{self.base_topic}/#")
                    await session.subscribe(self._sync_topic)
                    was_up = True
                    delay = self._timing.min_reconnect_delay_seconds
                    await self._listen(session, first)
                raise ConnectionFailed("The broker closed the connection")
            except Exception as error:
                if not isinstance(error, ConnectionFailed):
                    logger.exception("MQTT session failed unexpectedly")
                    error = ConnectionFailed(f"MQTT session failed: {error!r}")
                if not first.done():
                    if self.ready_timeout_seconds is not None:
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
            delay = min(delay * 2, self._timing.max_reconnect_delay_seconds)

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
        broker_echoes_markers = self._echo_received
        must_finish_replay = self._resyncing and broker_echoes_markers
        watchdog = asyncio.timeout(
            self._timing.sync_timeout_seconds if must_finish_replay else None
        )
        fallback: asyncio.TimerHandle | None = None
        if self._resyncing and not broker_echoes_markers:
            fallback = asyncio.get_running_loop().call_later(
                self._timing.sync_timeout_seconds, self._finish_replay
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
            self._handle_sync_echo(message)
            return
        events = self._decoder.feed(
            message.topic,
            message.payload,
            at=self._clock(),
            retained=message.retain,
        )
        self._publish(events)
        self._update_readiness()

    def _handle_sync_echo(self, message: Message) -> None:
        if message.retain:
            return
        if point := self._pending_syncs.get(message.payload):
            self._echo_received = True
            point.echoed.set()
            return
        ends_own_retained_burst = message.payload == self._replay_marker
        if not ends_own_retained_burst:
            return
        self._echo_received = True
        self._finish_replay()
        self._update_readiness()

    def _update_readiness(self) -> None:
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


def _broker_address(url: str, credentials: Credentials | None) -> BrokerAddress:
    address = BrokerAddress.parse(url)
    if credentials is None:
        return address
    return address.with_credentials(
        username=credentials.username, password=credentials.password
    )


def _client_id(requested: str | None) -> str:
    return requested if requested is not None else f"z2mify-{secrets.token_hex(4)}"


class _SyncPoint:
    def __init__(self, session: Session, topic: str) -> None:
        self.marker = secrets.token_bytes(16)
        self.echoed = asyncio.Event()
        self._task = asyncio.create_task(self._round_trip(session, topic))

    async def wait(self, seconds: float) -> None:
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
