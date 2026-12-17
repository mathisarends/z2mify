"""Zigbee2MQTT's expose schema, as published in `definition.exposes`.

`Expose` is a discriminated union on `type`, so consumers can dispatch with
`match`:

```python
match expose:
    case NumericExpose(name="temperature", unit=unit): ...
    case BinaryExpose(value_on=on, value_off=off): ...
    case LightExpose(features=features): ...
```

Types Zigbee2MQTT adds later parse as `UnknownExpose` instead of failing.
See https://www.zigbee2mqtt.io/guide/usage/exposes.html for the format.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from enum import IntFlag, StrEnum
from math import isclose, isfinite
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    JsonValue,
    Tag,
    TypeAdapter,
    ValidationError,
)

from z2mify.errors import CapabilityNotWritable


class Access(IntFlag):
    """The `access` bits of an expose."""

    PUBLISHED = 0b001
    SETTABLE = 0b010
    GETTABLE = 0b100


class ExposeType(StrEnum):
    """The `type` of an expose: generic value types, then specific devices."""

    NUMERIC = "numeric"
    BINARY = "binary"
    ENUM = "enum"
    TEXT = "text"
    COMPOSITE = "composite"
    LIST = "list"
    LIGHT = "light"
    SWITCH = "switch"
    CLIMATE = "climate"
    LOCK = "lock"
    COVER = "cover"
    FAN = "fan"


class ExposedFeature(BaseModel):
    """One feature a device exposes: what every expose type has in common."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    name: str | None = None
    label: str | None = None
    description: str | None = None
    key: str | None = Field(default=None, alias="property")
    endpoint: str | None = None
    access: Access = Access(0)
    category: str | None = None

    @property
    def published(self) -> bool:
        return Access.PUBLISHED in self.access

    @property
    def settable(self) -> bool:
        return Access.SETTABLE in self.access

    @property
    def gettable(self) -> bool:
        return Access.GETTABLE in self.access


class Preset(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    name: str
    value: JsonValue
    description: str | None = None


class NumericExpose(ExposedFeature):
    model_config = ConfigDict(allow_inf_nan=False)

    type: Literal[ExposeType.NUMERIC] = ExposeType.NUMERIC
    unit: str | None = None
    value_min: float | None = None
    value_max: float | None = None
    value_step: float | None = None
    presets: tuple[Preset, ...] = ()


class BinaryExpose(ExposedFeature):
    type: Literal[ExposeType.BINARY] = ExposeType.BINARY
    value_on: JsonValue = True
    value_off: JsonValue = False
    value_toggle: JsonValue = None


class EnumExpose(ExposedFeature):
    type: Literal[ExposeType.ENUM] = ExposeType.ENUM
    values: tuple[JsonValue, ...] = ()


class TextExpose(ExposedFeature):
    type: Literal[ExposeType.TEXT] = ExposeType.TEXT


class CompositeExpose(ExposedFeature):
    """A structured value such as `color` (`color_xy`, `color_hs`)."""

    type: Literal[ExposeType.COMPOSITE] = ExposeType.COMPOSITE
    features: tuple[Expose, ...] = ()


class ListExpose(ExposedFeature):
    type: Literal[ExposeType.LIST] = ExposeType.LIST
    item_type: Expose | None = None


class LightExpose(ExposedFeature):
    type: Literal[ExposeType.LIGHT] = ExposeType.LIGHT
    features: tuple[Expose, ...] = ()


class SwitchExpose(ExposedFeature):
    type: Literal[ExposeType.SWITCH] = ExposeType.SWITCH
    features: tuple[Expose, ...] = ()


class SpecificExpose(ExposedFeature):
    """A group of properties for a climate, lock, cover or fan endpoint."""

    type: Literal[ExposeType.CLIMATE, ExposeType.LOCK, ExposeType.COVER, ExposeType.FAN]
    features: tuple[Expose, ...] = ()


class UnknownExpose(ExposedFeature):
    """An expose type this version of z2mify does not know."""

    type: str
    features: tuple[Expose, ...] = ()


_SPECIFIC_TAG = "specific"
_UNKNOWN_TAG = "unknown"
_SPECIFIC_TYPES = frozenset(
    {ExposeType.CLIMATE, ExposeType.LOCK, ExposeType.COVER, ExposeType.FAN}
)


def _expose_tag(value: Any) -> str:
    kind = (
        value.get("type") if isinstance(value, dict) else getattr(value, "type", None)
    )
    if not isinstance(kind, str):
        return _UNKNOWN_TAG
    if kind in _SPECIFIC_TYPES:
        return _SPECIFIC_TAG
    if kind in ExposeType.__members__.values():
        return str(kind)
    return _UNKNOWN_TAG


type Expose = Annotated[
    Annotated[NumericExpose, Tag(ExposeType.NUMERIC)]
    | Annotated[BinaryExpose, Tag(ExposeType.BINARY)]
    | Annotated[EnumExpose, Tag(ExposeType.ENUM)]
    | Annotated[TextExpose, Tag(ExposeType.TEXT)]
    | Annotated[CompositeExpose, Tag(ExposeType.COMPOSITE)]
    | Annotated[ListExpose, Tag(ExposeType.LIST)]
    | Annotated[LightExpose, Tag(ExposeType.LIGHT)]
    | Annotated[SwitchExpose, Tag(ExposeType.SWITCH)]
    | Annotated[SpecificExpose, Tag(_SPECIFIC_TAG)]
    | Annotated[UnknownExpose, Tag(_UNKNOWN_TAG)],
    Discriminator(_expose_tag),
]
"""Any expose, discriminated on its `type`."""

for _model in (
    CompositeExpose,
    ListExpose,
    LightExpose,
    SwitchExpose,
    SpecificExpose,
    UnknownExpose,
):
    _model.model_rebuild()

_EXPOSE: TypeAdapter[Expose] = TypeAdapter(Expose)
_EXPOSES: TypeAdapter[list[Expose]] = TypeAdapter(list[Expose])


def parse_exposes(raw: Iterable[Any]) -> list[Expose]:
    """Validate raw `definition.exposes` entries into typed exposes."""
    return _EXPOSES.validate_python(list(raw))


def salvage_exposes(
    raw: Iterable[object], *, on_malformed: Callable[[ValidationError], None]
) -> list[Expose]:
    """Like `parse_exposes`, but leaves out malformed entries instead of raising.

    A malformed feature inside a light or climate costs only that feature.
    """
    salvaged = (_salvage(entry, on_malformed) for entry in raw)
    return [expose for expose in salvaged if expose is not None]


def keyed(expose: Expose, *, endpoint: str | None = None) -> Iterator[Expose]:
    """Yield the outermost exposes that own a payload key.

    A composite with a key (`color` for `color_xy`) is one value, so its
    nested features are not yielded separately.
    """
    if expose.endpoint is None and endpoint is not None:
        expose = expose.model_copy(update={"endpoint": endpoint})
    if expose.key is not None:
        yield expose
        return
    for feature in _features_of(expose):
        yield from keyed(feature, endpoint=expose.endpoint)


def key_of(expose: ExposedFeature | None) -> str | None:
    return None if expose is None else expose.key


def same_value(left: object, right: object) -> bool:
    # JSON true and 1 compare equal in Python but are distinct Zigbee values.
    return left == right and isinstance(left, bool) == isinstance(right, bool)


def validate_write(expose: Expose, value: JsonValue) -> None:
    """Check `value` against the expose before it is published.

    Raises `CapabilityNotWritable` for read-only exposes and `ValueError` for
    values outside the expose's type, range or enum.
    """
    if not expose.settable:
        raise CapabilityNotWritable(f"{expose.key!r} is not settable")
    match expose:
        case NumericExpose():
            _validate_numeric(expose, value)
        case BinaryExpose(value_on=on, value_off=off, value_toggle=toggle):
            allowed = [v for v in (on, off, toggle) if v is not None]
            if not any(same_value(value, v) for v in allowed):
                raise ValueError(f"{expose.key!r} accepts {allowed}, got {value!r}")
        case EnumExpose(values=values) if values and value not in values:
            raise ValueError(f"{expose.key!r} accepts {list(values)}, got {value!r}")
        case TextExpose() if not isinstance(value, str):
            raise ValueError(f"{expose.key!r} expects text, got {value!r}")


def _salvage(
    entry: object, on_malformed: Callable[[ValidationError], None]
) -> Expose | None:
    try:
        return _EXPOSE.validate_python(entry)
    except ValidationError as error:
        reason = error
    match entry:
        case {"features": list(features), **fields}:
            valid = salvage_exposes(features, on_malformed=on_malformed)
            try:
                return _EXPOSE.validate_python({**fields, "features": valid})
            except ValidationError as error:
                reason = error
    on_malformed(reason)
    return None


def _features_of(expose: Expose) -> tuple[Expose, ...]:
    match expose:
        case (
            CompositeExpose(features=features)
            | LightExpose(features=features)
            | SwitchExpose(features=features)
            | SpecificExpose(features=features)
            | UnknownExpose(features=features)
        ):
            return features
        case _:
            return ()


def _validate_numeric(expose: NumericExpose, value: JsonValue) -> None:
    if isinstance(value, str):
        if expose.presets and value not in {p.name for p in expose.presets}:
            raise ValueError(
                f"{expose.key!r} presets are {[p.name for p in expose.presets]}, "
                f"got {value!r}"
            )
        # Without declared presets, Zigbee2MQTT decides whether the name exists.
        return
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{expose.key!r} expects a number, got {value!r}")
    if isinstance(value, float) and not isfinite(value):
        raise ValueError(f"{expose.key!r} expects a finite number")
    low, high = expose.value_min, expose.value_max
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"{expose.key!r} must be within [{low}, {high}], got {value}")
    step = expose.value_step
    if step is not None and step > 0:
        steps = (value - (low if low is not None else 0)) / step
        if not isfinite(steps) or not isclose(
            steps, round(steps), rel_tol=0, abs_tol=1e-8
        ):
            raise ValueError(f"{expose.key!r} requires steps of {step}, got {value}")
