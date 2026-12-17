"""Reading raw state values the way an expose declares them."""

from typing import TypeGuard

from pydantic import JsonValue

from z2mify.exposes import same_value


def is_on(raw: object, value_on: JsonValue, value_off: JsonValue) -> bool | None:
    if raw is None:
        return None
    if same_value(raw, value_on):
        return True
    if same_value(raw, value_off):
        return False
    return None


def as_float(raw: object) -> float | None:
    return float(raw) if is_number(raw) else None


def is_number(raw: object) -> TypeGuard[int | float]:
    return isinstance(raw, int | float) and not isinstance(raw, bool)
