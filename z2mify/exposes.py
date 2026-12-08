"""Zigbee2MQTT's expose schema, as published in `definition.exposes`.

See https://www.zigbee2mqtt.io/guide/usage/exposes.html for the format.
"""

from collections.abc import Iterator
from enum import IntFlag

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from z2mify.errors import CapabilityNotWritable


class Access(IntFlag):
    """The `access` bits of an expose."""

    PUBLISHED = 0b001
    SETTABLE = 0b010
    GETTABLE = 0b100


class Expose(BaseModel):
    """One feature a device exposes, possibly with nested features."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    type: str
    name: str | None = None
    label: str | None = None
    description: str | None = None
    key: str | None = Field(default=None, alias="property")
    endpoint: str | None = None
    access: int = 0
    unit: str | None = None
    value_min: float | None = None
    value_max: float | None = None
    value_step: float | None = None
    values: tuple[JsonValue, ...] | None = None
    value_on: JsonValue = None
    value_off: JsonValue = None
    value_toggle: JsonValue = None
    features: tuple["Expose", ...] = ()

    @property
    def published(self) -> bool:
        return bool(self.access & Access.PUBLISHED)

    @property
    def settable(self) -> bool:
        return bool(self.access & Access.SETTABLE)

    @property
    def gettable(self) -> bool:
        return bool(self.access & Access.GETTABLE)

    def keyed(self) -> Iterator["Expose"]:
        """Yield the outermost exposes that own a payload key.

        A composite with a key (`color` for `color_xy`) is one value, so its
        nested features are not yielded separately.
        """
        if self.key is not None:
            yield self
            return
        for feature in self.features:
            yield from feature.keyed()


def validate_write(expose: Expose, value: JsonValue) -> None:
    """Check `value` against the expose before it is published.

    Raises `CapabilityNotWritable` for read-only exposes and `ValueError` for
    values outside the expose's type, range or enum.
    """
    if not expose.settable:
        raise CapabilityNotWritable(f"{expose.key!r} is not settable")
    match expose.type:
        case "numeric":
            _validate_numeric(expose, value)
        case "binary":
            allowed = [expose.value_on, expose.value_off, expose.value_toggle]
            if value not in [v for v in allowed if v is not None]:
                raise ValueError(f"{expose.key!r} accepts {allowed}, got {value!r}")
        case "enum":
            if expose.values is not None and value not in expose.values:
                raise ValueError(
                    f"{expose.key!r} accepts {list(expose.values)}, got {value!r}"
                )
        case "text":
            if not isinstance(value, str):
                raise ValueError(f"{expose.key!r} expects text, got {value!r}")


def _validate_numeric(expose: Expose, value: JsonValue) -> None:
    # Numeric features also accept the names of their presets, e.g.
    # `color_temp: "warmest"`.
    if isinstance(value, str):
        return
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{expose.key!r} expects a number, got {value!r}")
    low, high = expose.value_min, expose.value_max
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"{expose.key!r} must be within [{low}, {high}], got {value}")
