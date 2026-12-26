import json
import logging
from datetime import datetime
from typing import Any, get_args

from z2mify.device import Device, DeviceCollection, Group
from z2mify.errors import MalformedPayload
from z2mify.events import AnyEvent, BridgeStateChanged, MessageSkipped
from z2mify.live import BridgeTopic, Command, Commander, parse_availability
from z2mify.registry import Registry
from z2mify.rooms import RoomResolver

logger = logging.getLogger(__name__)

_BRIDGE_PREFIX = "bridge/"
_AVAILABILITY_SUFFIX = "/availability"
_COMMANDS: tuple[Command, ...] = get_args(Command.__value__)


class Decoder:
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
        return self._bridge_online

    def forget_bridge_state(self) -> None:
        self._bridge_online = None

    @property
    def devices_loaded(self) -> bool:
        return self._registry.devices_loaded

    @property
    def groups_loaded(self) -> bool:
        return self._registry.groups_loaded

    def reset_readiness(self) -> None:
        self._registry.reset_readiness()

    def feed(
        self, topic: str, payload: bytes, *, at: datetime, retained: bool = False
    ) -> list[AnyEvent]:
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
            logger.exception("Failed to handle a message on %s", topic)
            errors.append(repr(error))
        return [
            *(
                MessageSkipped(at=at, topic=topic, error=error, retained=retained)
                for error in (*self._registry.take_skipped(), *errors)
            ),
            *events,
        ]

    def _route(
        self, relative: str, payload: bytes, at: datetime, *, retained: bool
    ) -> list[AnyEvent]:
        if relative.startswith(_BRIDGE_PREFIX):
            return self._route_bridge(relative, payload, at)
        registry = self._registry
        if not registry.is_known(relative):
            if relative.endswith(_AVAILABILITY_SUFFIX):
                name = relative.removesuffix(_AVAILABILITY_SUFFIX)
                return registry.apply_availability(
                    name, _availability(payload), at, retained=retained
                )
            if _is_command(relative):
                return []
        return registry.apply_state(
            relative, json.loads(payload), at, retained=retained
        )

    def _route_bridge(
        self, relative: str, payload: bytes, at: datetime
    ) -> list[AnyEvent]:
        match relative:
            case BridgeTopic.DEVICES:
                return self._registry.apply_devices(json.loads(payload), at)
            case BridgeTopic.GROUPS:
                return self._registry.apply_groups(json.loads(payload))
            case BridgeTopic.STATE:
                return self._set_bridge_state(_availability(payload), at)
            case _:
                return []

    def _set_bridge_state(self, payload: object, at: datetime) -> list[AnyEvent]:
        online = parse_availability(payload)
        if online is None:
            raise MalformedPayload(f"Unknown bridge state {payload!r}")
        if online == self._bridge_online:
            return []
        self._bridge_online = online
        return [BridgeStateChanged(at=at, online=online)]


def _is_command(relative: str) -> bool:
    return any(
        relative.endswith(f"/{command}") or f"/{command}/" in relative
        for command in _COMMANDS
    )


def _availability(payload: bytes) -> Any:
    text = payload.decode()
    try:
        return json.loads(text)
    except ValueError:
        return text.strip()
