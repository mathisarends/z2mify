"""The mutable state behind each device and group.

Public models are frozen snapshots of Zigbee2MQTT metadata. Their live values,
availability and command channel sit here, shared by every snapshot of the
same device, so a `Device` held across a rename still reads current state and
sends commands to the current name.
"""

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import JsonValue

from z2mify.errors import CommandTimeout, Z2MError
from z2mify.exposes import (
    BinaryExpose,
    EnumExpose,
    Expose,
    NumericExpose,
    same_value,
)

type Expectation = Callable[[Any], bool]
type Command = Literal["set", "get"]
"""The topic suffix a command is published to: `<base>/<name>/<command>`."""

# Zigbee2MQTT lower-cases `state` commands, so `toggle` is as valid as `TOGGLE`.
_TOGGLE = "toggle"
_STOP = "stop"


@dataclass(eq=False)
class _Confirmation:
    expect: Mapping[str, Expectation]
    future: asyncio.Future[None]
    reported: set[str] = field(default_factory=set)


class Commander(ABC):
    """Publishes commands for a device or group; implemented by the client."""

    @property
    @abstractmethod
    def command_timeout(self) -> float:
        """Seconds a confirmed command waits for the matching state report."""

    @abstractmethod
    async def publish_command(
        self, name: str, command: Command, payload: Mapping[str, JsonValue]
    ) -> None:
        """Publish `payload` to `<base>/<name>/<command>`.

        Raises `ConnectionFailed` when the client has no broker session.
        """


class LiveEntity:
    def __init__(self, name: str, commander: Commander | None = None) -> None:
        self.name = name
        self.commander = commander
        self.values: dict[str, Any] = {}
        self.updated_at: dict[str, datetime] = {}
        self.available: bool | None = None
        self.last_seen: datetime | None = None
        self._waiters: list[_Confirmation] = []

    def detach(self) -> None:
        self.commander = None

    def merge(self, payload: Mapping[str, Any], received_at: datetime) -> None:
        """Merge a (possibly partial) state report into the cache."""
        seen = _parse_last_seen(payload.get("last_seen"))
        at = seen or received_at
        for key, value in payload.items():
            self.values[key] = value
            self.updated_at[key] = at
        if self.last_seen is None or at >= self.last_seen:
            self.last_seen = at
        self._resolve_waiters(payload)

    async def send(
        self,
        payload: Mapping[str, JsonValue],
        *,
        expect: Mapping[str, Expectation],
        confirm: bool = False,
    ) -> None:
        commander = self._require_commander()
        if not confirm:
            await commander.publish_command(self.name, "set", payload)
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiter = _Confirmation(expect, future)
        self._waiters.append(waiter)
        try:
            await commander.publish_command(self.name, "set", payload)
            async with asyncio.timeout(commander.command_timeout):
                await future
        except TimeoutError as error:
            raise CommandTimeout(
                f"{self.name!r} did not report {sorted(payload)} within "
                f"{commander.command_timeout:g} s"
            ) from error
        finally:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    async def request(self, keys: list[str]) -> None:
        if keys:
            await self._require_commander().publish_command(
                self.name, "get", dict.fromkeys(keys, "")
            )

    def _require_commander(self) -> Commander:
        if self.commander is None:
            raise Z2MError(f"{self.name!r} is not attached to a connected client")
        return self.commander

    def _resolve_waiters(self, payload: Mapping[str, Any]) -> None:
        for waiter in self._waiters:
            if waiter.future.done():
                continue
            expect = waiter.expect
            waiter.reported.update(expect.keys() & payload.keys())
            if all(
                key in waiter.reported and check(self.values[key])
                for key, check in expect.items()
            ):
                waiter.future.set_result(None)


def expect_reported(wanted: JsonValue, expose: Expose | None) -> Expectation:
    # A toggle depends on the previous state. A colour may be reported in
    # another colour space. In both cases only a fresh report is required.
    if isinstance(wanted, dict | list) or _is_command(wanted, _TOGGLE):
        return _present
    match expose:
        case BinaryExpose(value_toggle=toggle) if toggle is not None:
            if same_value(wanted, toggle):
                return _present
        case EnumExpose(name="state") if _is_command(wanted, _STOP):
            # A stopped cover reports where it stands, as `OPEN` or `CLOSE`.
            return _present
        case NumericExpose(presets=presets) if isinstance(wanted, str):
            for preset in presets:
                if preset.name == wanted:
                    by_name = expect_value(wanted)
                    by_value = expect_value(preset.value)
                    return lambda actual: by_name(actual) or by_value(actual)
    return expect_value(wanted)


def expect_value(wanted: object) -> Expectation:
    if isinstance(wanted, str):
        return lambda actual: (
            isinstance(actual, str) and actual.upper() == wanted.upper()
        )
    return lambda actual: same_value(actual, wanted)


def _is_command(wanted: object, command: str) -> bool:
    return isinstance(wanted, str) and wanted.lower() == command


def _present(_: object) -> bool:
    return True


def _parse_last_seen(raw: object) -> datetime | None:
    """Read `last_seen` in every format Zigbee2MQTT publishes.

    `ISO_8601`, `ISO_8601_local` are strings, `epoch` is milliseconds.
    """
    if isinstance(raw, str):
        try:
            seen = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return seen.astimezone(UTC) if seen.tzinfo else seen.replace(tzinfo=UTC)
    if isinstance(raw, int | float) and not isinstance(raw, bool) and raw > 0:
        return datetime.fromtimestamp(raw / 1000, UTC)
    return None


def parse_availability(payload: object) -> bool | None:
    """Read `{"state": "online"}` (Zigbee2MQTT >= 1.30) and bare `online`."""
    state = payload.get("state") if isinstance(payload, dict) else payload
    if state == "online":
        return True
    if state == "offline":
        return False
    return None
