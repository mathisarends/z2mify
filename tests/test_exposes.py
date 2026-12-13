from typing import Any

import pytest

from z2mify import CapabilityNotWritable
from z2mify.exposes import (
    BinaryExpose,
    CompositeExpose,
    EnumExpose,
    Expose,
    ExposeType,
    LightExpose,
    NumericExpose,
    Preset,
    SpecificExpose,
    TextExpose,
    UnknownExpose,
    keyed,
    parse_exposes,
    salvage_exposes,
    validate_write,
)


def _parse(raw: dict[str, Any]) -> Expose:
    return parse_exposes([raw])[0]


def _numeric(access: int = 7, **extra: Any) -> NumericExpose:
    return NumericExpose(
        name="brightness",
        key="brightness",
        access=access,
        value_min=0,
        value_max=254,
        **extra,
    )


def test_discriminates_on_type() -> None:
    exposes = parse_exposes(
        [
            {"type": "numeric", "property": "temperature", "unit": "°C"},
            {"type": "binary", "property": "occupancy"},
            {"type": "enum", "property": "mode", "values": ["a"]},
            {"type": "text", "property": "label"},
            {"type": "climate", "features": []},
            {
                "type": "hologram",
                "features": [{"type": "numeric", "property": "depth"}],
            },
        ]
    )

    assert [type(e) for e in exposes] == [
        NumericExpose,
        BinaryExpose,
        EnumExpose,
        TextExpose,
        SpecificExpose,
        UnknownExpose,
    ]


def test_dispatches_with_match_on_nested_features() -> None:
    light = _parse(
        {
            "type": "light",
            "features": [
                {
                    "type": "binary",
                    "name": "state",
                    "property": "state",
                    "value_on": "ON",
                },
                {
                    "type": "numeric",
                    "name": "brightness",
                    "property": "brightness",
                    "value_max": 254,
                },
            ],
        }
    )

    matched: tuple[object, float | None] | None
    match light:
        case LightExpose(
            features=[BinaryExpose(value_on=on), NumericExpose(value_max=high)]
        ):
            matched = (on, high)
        case _:
            matched = None

    assert matched == ("ON", 254.0)


def test_parses_property_as_key_and_access_bits() -> None:
    expose = _parse({"type": "numeric", "property": "brightness", "access": 5})

    assert expose.key == "brightness"
    assert (expose.published, expose.settable, expose.gettable) == (True, False, True)


def test_keyed_stops_at_composites_with_a_key() -> None:
    light = _parse(
        {
            "type": "light",
            "features": [
                {"type": "binary", "name": "state", "property": "state"},
                {
                    "type": "composite",
                    "name": "color_xy",
                    "property": "color",
                    "features": [{"type": "numeric", "name": "x", "property": "x"}],
                },
            ],
        }
    )

    assert isinstance(light, LightExpose)
    assert isinstance(light.features[1], CompositeExpose)
    assert [e.key for e in keyed(light)] == ["state", "color"]


def test_unknown_exposes_keep_their_type_and_features() -> None:
    unknown = _parse(
        {"type": "hologram", "features": [{"type": "text", "property": "label"}]}
    )

    assert isinstance(unknown, UnknownExpose)
    assert unknown.type == "hologram"
    assert _parse({"type": "lock"}).type is ExposeType.LOCK
    assert [e.key for e in keyed(unknown)] == ["label"]


def test_salvages_everything_around_malformed_exposes() -> None:
    color = {
        "type": "composite",
        "name": "color_xy",
        "property": "color",
        "features": [
            {"type": "numeric", "name": "x", "property": "x"},
            {"type": "numeric", "name": "y", "property": "y", "presets": None},
        ],
    }
    errors: list[Any] = []

    exposes = salvage_exposes(
        [
            {"type": "numeric", "property": "power"},
            {"type": "numeric", "property": "energy", "value_min": "low"},
            {
                "type": "light",
                "features": [{"type": "binary", "property": "state"}, color],
            },
            {"type": "light", "label": [], "features": [color]},
            "temperature",
        ],
        on_malformed=errors.append,
    )

    power, light = exposes
    assert power.key == "power"
    assert isinstance(light, LightExpose)
    state, salvaged_color = light.features
    assert state.key == "state"
    assert isinstance(salvaged_color, CompositeExpose)
    assert [f.key for f in salvaged_color.features] == ["x"]
    assert [e.errors()[0]["loc"][-1] for e in errors] == [
        "value_min",
        "presets",
        "presets",
        "label",
        "unknown",
    ]


@pytest.mark.parametrize("value", [0, 254, 100.5, "warmest"])
def test_accepts_numbers_in_range_and_presets(value: Any) -> None:
    # validate_write() returns nothing; a valid write is one that does not raise.
    assert validate_write(_numeric(), value) is None  # type: ignore[func-returns-value]


@pytest.mark.parametrize("value", [-1, 255, True, None, [1]])
def test_rejects_numbers_out_of_range(value: Any) -> None:
    with pytest.raises(ValueError, match="brightness"):
        validate_write(_numeric(), value)


def test_checks_declared_presets() -> None:
    expose = _numeric(presets=(Preset(name="warmest", value=500),))

    # validate_write() returns nothing; a valid write is one that does not raise.
    assert validate_write(expose, "warmest") is None  # type: ignore[func-returns-value]
    with pytest.raises(ValueError, match="presets"):
        validate_write(expose, "coolest")


def test_rejects_writes_to_read_only_exposes() -> None:
    with pytest.raises(CapabilityNotWritable):
        validate_write(_numeric(access=1), 10)


def test_validates_binary_enum_and_text_values() -> None:
    binary = BinaryExpose(
        key="state", access=7, value_on="ON", value_off="OFF", value_toggle="TOGGLE"
    )
    enum = EnumExpose(key="mode", access=2, values=("a", "b"))
    text = TextExpose(key="label", access=2)

    validate_write(binary, "TOGGLE")
    validate_write(enum, "b")
    validate_write(text, "hi")
    with pytest.raises(ValueError):
        validate_write(binary, "on")
    with pytest.raises(ValueError):
        validate_write(enum, "c")
    with pytest.raises(ValueError):
        validate_write(text, 1)
