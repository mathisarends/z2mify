"""Zigbee2MQTT traffic turned into devices, state and events, without I/O."""

import json
import logging
from datetime import datetime
from typing import Any, get_args

from z2mify.device import Device, DeviceCollection, Group
from z2mify.events import AnyEvent, BridgeStateChanged, MessageSkipped
from z2mify.live import Command, Commander, parse_availability
from z2mify.registry import Registry
from z2mify.rooms import RoomResolver

logger = logging.getLogger(__name__)

_AVAILABILITY_SUFFIX = "/availability"
_COMMANDS: tuple[Command, ...] = get_args(Command.__value__)


class Decoder:
    """The synchronous core of `Z2M`: messages in, registry updates and events out.

    It does no I/O and never reads the clock, so the same messages fed with the
    same times always give the same events. That makes recorded traffic
    replayable against a virtual clock:

    ```python
    decoder = Decoder()
    for topic, payload, at in recording:
        for event in decoder.feed(topic, payload, at=at):
            ...
    ```

    Devices from a decoder without a `commander` cannot send commands; connect
    a `Z2M` for that.
    """

    def __init__(
        self,
        *,
        base_topic: str = "zigbee2mqtt",
        rooms: RoomResolver | None = None,
        commander: Commander | None = None,
    ) -> None:
        self.base_topic = base_topic.rstrip("/")
        self._registry = Registry(commander=commander, rooms=rooms)
        self._bridge_online: bool | None = None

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

    def find_group(self, name: str) -> Group | None:
        return self._registry.find_group(name)

    def rooms(self) -> list[str]:
        return self._registry.rooms()

    @property
    def bridge_online(self) -> bool | None:
        """Whether Zigbee2MQTT is running, from `bridge/state`; `None` until known."""
        return self._bridge_online

    def forget_bridge_state(self) -> None:
        """Treat the bridge state as unknown, e.g. while the broker is unreachable.

        The next `bridge/state` emits `BridgeStateChanged` again, even when it
        repeats the state from before.
        """
        self._bridge_online = None

    @property
    def devices_loaded(self) -> bool:
        """Whether a `bridge/devices` message was decoded."""
        return self._registry.devices_loaded

    @property
    def groups_loaded(self) -> bool:
        """Whether a `bridge/groups` message was decoded."""
        return self._registry.groups_loaded

    def reset_readiness(self) -> None:
        """Wait for the next `bridge/devices` and `bridge/groups` again."""
        self._registry.reset_readiness()

    def feed(
        self, topic: str, payload: bytes, *, at: datetime, retained: bool = False
    ) -> list[AnyEvent]:
        """Apply one MQTT message and return the events it caused, stamped `at`.

        `retained` is the message's MQTT retain flag; the events carry it.
        Topics outside `base_topic`, empty payloads (a cleared retained
        message) and the client's own `/set` and `/get` give no events.
        Malformed payloads are logged and skipped, with a `MessageSkipped`.
        """
        relative = topic.removeprefix(f"{self.base_topic}/")
        if relative == topic or not payload:
            return []
        events: list[AnyEvent] = []
        errors: list[str] = []
        try:
            events = self._route(relative, payload, at, retained=retained)
        except ValueError as error:
            logger.warning("Skipping malformed payload on %s: %s", topic, error)
            errors.append(str(error))
        except Exception as error:
            # Payloads must never take the caller down.
            logger.exception("Failed to handle a message on %s", topic)
            errors.append(repr(error))
        return [
            *(
                MessageSkipped(at=at, topic=topic, error=error, retained=retained)
                for error in (*self._registry.take_skipped(), *errors)
            ),
            *events,
        ]

    # One flat branch per kind of Zigbee2MQTT topic, checked in priority order.
    def _route(  # noqa: PLR0911
        self, relative: str, payload: bytes, at: datetime, *, retained: bool
    ) -> list[AnyEvent]:
        registry = self._registry
        if relative == "bridge/devices":
            return registry.apply_devices(json.loads(payload), at)
        if relative == "bridge/groups":
            return registry.apply_groups(json.loads(payload))
        if relative == "bridge/state":
            return self._set_bridge_state(_availability(payload), at)
        if relative.startswith("bridge/"):
            return []
        if registry.is_known(relative):
            return registry.apply_state(
                relative, json.loads(payload), at, retained=retained
            )
        if relative.endswith(_AVAILABILITY_SUFFIX):
            name = relative.removesuffix(_AVAILABILITY_SUFFIX)
            return registry.apply_availability(
                name, _availability(payload), at, retained=retained
            )
        if any(
            relative.endswith(f"/{command}") or f"/{command}/" in relative
            for command in _COMMANDS
        ):
            return []
        return registry.apply_state(
            relative, json.loads(payload), at, retained=retained
        )

    def _set_bridge_state(self, payload: object, at: datetime) -> list[AnyEvent]:
        online = parse_availability(payload)
        if online is None:
            raise ValueError(f"Unknown bridge state {payload!r}")
        if online == self._bridge_online:
            return []
        self._bridge_online = online
        return [BridgeStateChanged(at=at, online=online)]


def _availability(payload: bytes) -> Any:
    text = payload.decode()
    try:
        return json.loads(text)
    except ValueError:
        # Zigbee2MQTT before 1.30 published bare `online` / `offline`.
        return text.strip()
