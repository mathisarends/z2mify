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

from z2mify.errors import CapabilityNotWritable, InvalidCommand


class Access(IntFlag):
    PUBLISHED = 0b001
    SETTABLE = 0b010
    GETTABLE = 0b100


class ExposeType(StrEnum):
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
    type: Literal[ExposeType.CLIMATE, ExposeType.LOCK, ExposeType.COVER, ExposeType.FAN]
    features: tuple[Expose, ...] = ()


class UnknownExpose(ExposedFeature):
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

for _model in (
    CompositeExpose,
    ListExpose,
    LightExpose,
    SwitchExpose,
    SpecificExpose,
    UnknownExpose,
):
    _model.model_rebuild()

_EXPOSE_ADAPTER: TypeAdapter[Expose] = TypeAdapter(Expose)
_EXPOSES_ADAPTER: TypeAdapter[list[Expose]] = TypeAdapter(list[Expose])


def parse_exposes(raw: Iterable[Any]) -> list[Expose]:
    return _EXPOSES_ADAPTER.validate_python(list(raw))


def salvage_exposes(
    raw: Iterable[object], *, on_malformed: Callable[[ValidationError], None]
) -> list[Expose]:
    salvaged = (_salvage(entry, on_malformed) for entry in raw)
    return [expose for expose in salvaged if expose is not None]


def keyed(expose: Expose, *, endpoint: str | None = None) -> Iterator[Expose]:
    if expose.endpoint is None and endpoint is not None:
        expose = expose.model_copy(update={"endpoint": endpoint})
    if expose.key is not None:
        yield expose
        return
    for feature in _features_of(expose):
        yield from keyed(feature, endpoint=expose.endpoint)


def key_of(expose: ExposedFeature | None) -> str | None:
    return None if expose is None else expose.key


def same_json_value(left: object, right: object) -> bool:
    return left == right and isinstance(left, bool) == isinstance(right, bool)


def validate_write(expose: Expose, value: JsonValue) -> None:
    if not expose.settable:
        raise CapabilityNotWritable(f"{expose.key!r} is not settable")
    match expose:
        case NumericExpose():
            _validate_numeric(expose, value)
        case BinaryExpose(value_on=on, value_off=off, value_toggle=toggle):
            allowed = [v for v in (on, off, toggle) if v is not None]
            if not any(same_json_value(value, v) for v in allowed):
                raise InvalidCommand(f"{expose.key!r} accepts {allowed}, got {value!r}")
        case EnumExpose(values=values) if values and value not in values:
            raise InvalidCommand(
                f"{expose.key!r} accepts {list(values)}, got {value!r}"
            )
        case TextExpose() if not isinstance(value, str):
            raise InvalidCommand(f"{expose.key!r} expects text, got {value!r}")


def _salvage(
    entry: object, on_malformed: Callable[[ValidationError], None]
) -> Expose | None:
    try:
        return _EXPOSE_ADAPTER.validate_python(entry)
    except ValidationError as error:
        reason = error
    match entry:
        case {"features": list(features), **fields}:
            valid = salvage_exposes(features, on_malformed=on_malformed)
            try:
                return _EXPOSE_ADAPTER.validate_python({**fields, "features": valid})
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
            raise InvalidCommand(
                f"{expose.key!r} presets are {[p.name for p in expose.presets]}, "
                f"got {value!r}"
            )
        return
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise InvalidCommand(f"{expose.key!r} expects a number, got {value!r}")
    if isinstance(value, float) and not isfinite(value):
        raise InvalidCommand(f"{expose.key!r} expects a finite number")
    low, high = expose.value_min, expose.value_max
    below_range = low is not None and value < low
    above_range = high is not None and value > high
    if below_range or above_range:
        raise InvalidCommand(
            f"{expose.key!r} must be within [{low}, {high}], got {value}"
        )
    step = expose.value_step
    if step is not None and step > 0:
        steps = (value - (low if low is not None else 0)) / step
        if not isfinite(steps) or not isclose(
            steps, round(steps), rel_tol=0, abs_tol=1e-8
        ):
            raise InvalidCommand(
                f"{expose.key!r} requires steps of {step}, got {value}"
            )
