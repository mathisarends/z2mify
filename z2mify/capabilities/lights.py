import re
from enum import StrEnum
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, JsonValue, computed_field

from z2mify.capabilities.capability import Capability, CapabilityType
from z2mify.capabilities.values import is_number, is_on
from z2mify.live import Expectation, expect_value

_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
# Z2M reports brightness and mireds as the device rounds them.
_ROUNDING_TOLERANCE = 2
_XY_TOLERANCE = 0.0002


class ColorMode(StrEnum):
    """A colour space a light accepts, from its `color_xy` / `color_hs` expose."""

    XY = "xy"
    HS = "hs"


# smelt: ignore-next[modeling/anonymous-tuple-record] -- Callers pass a plain pair.
type ColorValue = str | tuple[float, float]
"""`"#rrggbb"` or a CIE `(x, y)` pair."""


class ValueRange(NamedTuple):
    """Inclusive bounds; unpacks and compares like the pair `(low, high)`."""

    low: int
    high: int

    def __str__(self) -> str:
        return f"({self.low}, {self.high})"


class LightState(BaseModel):
    """A light's state in friendly units."""

    model_config = ConfigDict(frozen=True)

    is_on: bool | None
    brightness: float | None
    """0.0-1.0"""
    color_temp: int | None
    """Kelvin"""
    color: dict[str, JsonValue] | None


class Light(Capability):
    """A light. Brightness is 0.0-1.0 and colour temperature is in Kelvin.

    Ranges are kept in Zigbee2MQTT's units: `brightness_range` in device
    steps (usually `(0, 254)`) and `color_temp_range` in mireds.
    """

    type: Literal[CapabilityType.LIGHT] = CapabilityType.LIGHT

    state_key: str
    value_on: JsonValue = "ON"
    value_off: JsonValue = "OFF"
    brightness_key: str | None = None
    brightness_range: ValueRange | None = None
    color_temp_key: str | None = None
    color_temp_range: ValueRange | None = None
    color_key: str | None = None
    color_modes: tuple[ColorMode, ...] = ()

    @property
    def keys(self) -> tuple[str, ...]:
        keys = (
            self.state_key,
            self.brightness_key,
            self.color_temp_key,
            self.color_key,
        )
        return tuple(k for k in keys if k is not None)

    @computed_field
    @property
    def value(self) -> LightState:
        color = self._raw(self.color_key)
        return LightState(
            is_on=self.is_on,
            brightness=self.brightness,
            color_temp=self.color_temp,
            color=color if isinstance(color, dict) else None,
        )

    @property
    def is_on(self) -> bool | None:
        return is_on(self._raw(self.state_key), self.value_on, self.value_off)

    @property
    def brightness(self) -> float | None:
        raw = self._raw(self.brightness_key)
        if not is_number(raw) or self.brightness_range is None:
            return None
        low, high = self.brightness_range
        return round((raw - low) / (high - low), 4) if high > low else None

    @property
    def color_temp(self) -> int | None:
        raw = self._raw(self.color_temp_key)
        return round(1_000_000 / raw) if is_number(raw) and raw > 0 else None

    @property
    def kelvin_range(self) -> ValueRange | None:
        if self.color_temp_range is None:
            return None
        low, high = self.color_temp_range
        return ValueRange(
            low=round(1_000_000 / high), high=round(1_000_000 / max(low, 1))
        )

    async def turn_on(
        self,
        *,
        brightness: float | None = None,
        color_temp: int | None = None,
        color: ColorValue | None = None,
        transition: float | None = None,
        confirm: bool = False,
    ) -> None:
        """Turn the light on.

        `brightness` is 0.0-1.0, `color_temp` is Kelvin, `color` is `"#rrggbb"`
        or a CIE `(x, y)` pair and `transition` is in seconds.
        """
        state_key = self._require_writable(self.state_key, self.access)
        payload: dict[str, JsonValue] = {state_key: self.value_on}
        expect: dict[str, Expectation] = {state_key: expect_value(self.value_on)}
        if brightness is not None:
            key, raw = self._brightness_payload(brightness)
            payload[key] = raw
            expect[key] = _near(raw)
        if color_temp is not None:
            key, mired = self._color_temp_payload(color_temp)
            payload[key] = mired
            expect[key] = _near(mired)
        if color is not None:
            key, value = self._color_payload(color)
            payload[key] = value
            expect[key] = _expect_color(color)
        _add_transition(payload, transition)
        await self._live.send(payload, expect=expect, confirm=confirm)

    async def turn_off(
        self, *, transition: float | None = None, confirm: bool = False
    ) -> None:
        state_key = self._require_writable(self.state_key, self.access)
        payload: dict[str, JsonValue] = {state_key: self.value_off}
        _add_transition(payload, transition)
        await self._live.send(
            payload, expect={state_key: expect_value(self.value_off)}, confirm=confirm
        )

    async def toggle(
        self, *, transition: float | None = None, confirm: bool = False
    ) -> None:
        if self.is_on:
            await self.turn_off(transition=transition, confirm=confirm)
        else:
            await self.turn_on(transition=transition, confirm=confirm)

    def _brightness_payload(self, brightness: float) -> tuple[str, int]:
        if self.brightness_key is None or self.brightness_range is None:
            raise ValueError(f"{self.name} has no adjustable brightness")
        if not 0.0 <= brightness <= 1.0:
            raise ValueError(f"brightness must be within [0.0, 1.0], got {brightness}")
        low, high = self.brightness_range
        return self.brightness_key, round(low + brightness * (high - low))

    def _color_temp_payload(self, kelvin: int) -> tuple[str, int]:
        if self.color_temp_key is None:
            raise ValueError(f"{self.name} has no adjustable colour temperature")
        if kelvin <= 0:
            raise ValueError(f"color_temp must be positive Kelvin, got {kelvin}")
        mired = round(1_000_000 / kelvin)
        if self.color_temp_range is not None:
            low, high = self.color_temp_range
            if not low <= mired <= high:
                raise ValueError(
                    f"color_temp must be within {self.kelvin_range} K, got {kelvin} K"
                )
        return self.color_temp_key, mired

    def _color_payload(self, color: ColorValue) -> tuple[str, JsonValue]:
        if self.color_key is None:
            raise ValueError(f"{self.name} has no adjustable colour")
        if isinstance(color, str):
            if not _HEX_COLOR.fullmatch(color):
                raise ValueError(f"color must look like '#rrggbb', got {color!r}")
            return self.color_key, {"hex": color}
        x, y = color
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"CIE x/y must be within [0.0, 1.0], got {color}")
        return self.color_key, {"x": x, "y": y}


def _near(wanted: int) -> Expectation:
    return lambda actual: (
        is_number(actual) and abs(actual - wanted) <= _ROUNDING_TOLERANCE
    )


def _expect_color(color: ColorValue) -> Expectation:
    x, y = _hex_to_xy(color) if isinstance(color, str) else color

    def matches(actual: object) -> bool:
        match actual:
            case {"x": int() | float() as actual_x, "y": int() | float() as actual_y}:
                return (
                    is_number(actual_x)
                    and is_number(actual_y)
                    and abs(actual_x - x) <= _XY_TOLERANCE
                    and abs(actual_y - y) <= _XY_TOLERANCE
                )
            case {"hex": str(reported)} if isinstance(color, str):
                return reported.lower() == color.lower()
            case _:
                return False

    return matches


class _Chromaticity(NamedTuple):
    x: float
    y: float


def _hex_to_xy(color: str) -> _Chromaticity:
    def linear(channel: int) -> float:
        value = channel / 255
        return ((value + 0.055) / 1.055) ** 2.4 if value > 0.04045 else value / 12.92

    red, green, blue = map(linear, bytes.fromhex(color[1:]))
    # Match Zigbee2MQTT's Wide RGB D65 conversion for hex commands.
    x = 0.664511 * red + 0.154324 * green + 0.162028 * blue
    y = 0.283881 * red + 0.668433 * green + 0.047685 * blue
    z = 0.000088 * red + 0.072310 * green + 0.986039 * blue
    total = x + y + z
    return _Chromaticity(x / total, y / total) if total else _Chromaticity(0.0, 0.0)


def _add_transition(payload: dict[str, JsonValue], transition: float | None) -> None:
    if transition is None:
        return
    if transition < 0:
        raise ValueError(f"transition must not be negative, got {transition}")
    payload["transition"] = transition
