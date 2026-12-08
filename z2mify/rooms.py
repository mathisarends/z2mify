"""Rooms are labels only. Zigbee2MQTT has no concept of them.

By default, the part of a friendly name before the first `/` is the room:
`arbeitszimmer/klima` is in `arbeitszimmer`, `flur-sensor` is in no room.
"""

from collections.abc import Callable, Mapping

from z2mify.device import Device, normalize_ieee

type RoomResolver = Mapping[str, str] | Callable[[Device], str | None]
"""Either a mapping keyed by IEEE address or friendly name, or a callable."""


def resolve_room(device: Device, rooms: RoomResolver | None) -> str | None:
    if isinstance(rooms, Mapping):
        for key, room in rooms.items():
            if normalize_ieee(key) == device.ieee:
                return room
        if device.name in rooms:
            return rooms[device.name]
    elif rooms is not None:
        return rooms(device)
    return _room_from_name(device.name)


def _room_from_name(name: str) -> str | None:
    room, separator, rest = name.partition("/")
    return room if separator and room and rest else None
