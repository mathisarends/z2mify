import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self, TypeVar

from pydantic import AfterValidator, JsonValue, WrapSerializer

from z2mify.errors import CommandTimeout, Z2MError
from z2mify.exposes import (
    BinaryExpose,
    EnumExpose,
    Expose,
    NumericExpose,
    same_json_value,
)

type Expectation = Callable[[Any], bool]
type Command = Literal["set", "get"]
type Payload = dict[str, JsonValue]

_Key = TypeVar("_Key")
_Value = TypeVar("_Value")
ReadOnlyMapping = Annotated[
    Mapping[_Key, _Value],
    AfterValidator(MappingProxyType),
    WrapSerializer(lambda value, serialize: serialize(dict(value))),
]

_TOGGLE = "toggle"
_STOP = "stop"
_MILLISECONDS_PER_SECOND = 1000


class BridgeTopic(StrEnum):
    DEVICES = "bridge/devices"
    GROUPS = "bridge/groups"
    STATE = "bridge/state"


class _Confirmation:
    def __init__(self, expect: Mapping[str, Expectation]) -> None:
        self._expect = expect
        self._reported: set[str] = set()
        self._confirmed = asyncio.Event()

    async def wait(self) -> None:
        await self._confirmed.wait()

    def observe(
        self, payload: Mapping[str, JsonValue], current: Callable[[str], JsonValue]
    ) -> None:
        self._reported.update(self._expect.keys() & payload.keys())
        if all(
            key in self._reported and check(current(key))
            for key, check in self._expect.items()
        ):
            self._confirmed.set()


class Commander(ABC):
    """Publishes commands for a device or group; implemented by the client."""

    @property
    @abstractmethod
    def command_timeout_seconds(self) -> float:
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
        self._readings: dict[str, _Reading] = {}
        self.available: bool | None = None
        self.last_seen: datetime | None = None
        self._waiters: list[_Confirmation] = []

    @classmethod
    def snapshot(
        cls, name: str, raw: Mapping[str, JsonValue], updated_at: Mapping[str, datetime]
    ) -> Self:
        live = cls(name)
        live._readings = {
            key: _Reading(value, updated_at.get(key)) for key, value in raw.items()
        }
        return live

    def value(self, key: str) -> JsonValue:
        reading = self._readings.get(key)
        return reading.value if reading is not None else None

    def updated_at(self, key: str) -> datetime | None:
        reading = self._readings.get(key)
        return reading.updated_at if reading is not None else None

    def raw(self) -> Payload:
        return {key: reading.value for key, reading in self._readings.items()}

    def timestamps(self) -> dict[str, datetime]:
        return {
            key: reading.updated_at
            for key, reading in self._readings.items()
            if reading.updated_at is not None
        }

    def detach(self) -> None:
        self.commander = None

    def merge(self, payload: Mapping[str, JsonValue], received_at: datetime) -> None:
        seen = _parse_last_seen(payload.get("last_seen"))
        at = seen or received_at
        for key, value in payload.items():
            self._readings[key] = _Reading(value, at)
        if self.last_seen is None or at >= self.last_seen:
            self.last_seen = at
        for waiter in self._waiters:
            waiter.observe(payload, self.value)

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
        waiter = _Confirmation(expect)
        self._waiters.append(waiter)
        try:
            await commander.publish_command(self.name, "set", payload)
            async with asyncio.timeout(commander.command_timeout_seconds):
                await waiter.wait()
        except TimeoutError as error:
            raise CommandTimeout(
                f"{self.name!r} did not report {sorted(payload)} within "
                f"{commander.command_timeout_seconds:g} s"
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


def expect_reported(wanted: JsonValue, expose: Expose | None) -> Expectation:
    depends_on_previous_state = _is_command(wanted, _TOGGLE)
    may_return_in_another_color_space = isinstance(wanted, dict | list)
    if depends_on_previous_state or may_return_in_another_color_space:
        return _any_report
    match expose:
        case BinaryExpose(value_toggle=toggle) if toggle is not None:
            if same_json_value(wanted, toggle):
                return _any_report
        case EnumExpose(name="state") if _is_command(wanted, _STOP):
            return _any_report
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
    return lambda actual: same_json_value(actual, wanted)


@dataclass(frozen=True, slots=True)
class _Reading:
    value: JsonValue
    updated_at: datetime | None


def _is_command(wanted: object, command: str) -> bool:
    return isinstance(wanted, str) and wanted.lower() == command


def _any_report(_: object) -> bool:
    return True


def _parse_last_seen(raw: object) -> datetime | None:
    match raw:
        case str():
            try:
                seen = datetime.fromisoformat(raw)
            except ValueError:
                return None
            return seen.astimezone(UTC) if seen.tzinfo else seen.replace(tzinfo=UTC)
        case bool():
            return None
        case int() | float() if raw > 0:
            return datetime.fromtimestamp(raw / _MILLISECONDS_PER_SECOND, UTC)
        case _:
            return None


def parse_availability(payload: object) -> bool | None:
    state = payload.get("state") if isinstance(payload, dict) else payload
    if state == "online":
        return True
    if state == "offline":
        return False
    return None
