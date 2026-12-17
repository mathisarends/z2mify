from collections.abc import Callable, Mapping

from z2mify.device import Device, normalize_ieee

type RoomResolver = Mapping[str, str] | Callable[[Device], str | None]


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
