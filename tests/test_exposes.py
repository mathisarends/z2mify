import pytest

from z2mify import CapabilityNotWritable
from z2mify.exposes import Expose, validate_write


def _numeric(access: int = 7) -> Expose:
    return Expose.model_validate(
        {
            "type": "numeric",
            "name": "brightness",
            "property": "brightness",
            "access": access,
            "value_min": 0,
            "value_max": 254,
        }
    )


def test_parses_property_as_key_and_access_bits() -> None:
    expose = _numeric(access=5)

    assert expose.key == "brightness"
    assert (expose.published, expose.settable, expose.gettable) == (True, False, True)


def test_keyed_stops_at_composites_with_a_key() -> None:
    light = Expose.model_validate(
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

    assert [e.key for e in light.keyed()] == ["state", "color"]


@pytest.mark.parametrize("value", [0, 254, 100.5, "warmest"])
def test_accepts_numbers_in_range_and_presets(value: object) -> None:
    assert validate_write(_numeric(), value) is None  # type: ignore[arg-type,func-returns-value]


@pytest.mark.parametrize("value", [-1, 255, True, None, [1]])
def test_rejects_numbers_out_of_range(value: object) -> None:
    with pytest.raises(ValueError, match="brightness"):
        validate_write(_numeric(), value)  # type: ignore[arg-type]


def test_rejects_writes_to_read_only_exposes() -> None:
    with pytest.raises(CapabilityNotWritable):
        validate_write(_numeric(access=1), 10)


def test_validates_binary_enum_and_text_values() -> None:
    binary = Expose.model_validate(
        {
            "type": "binary",
            "property": "state",
            "access": 7,
            "value_on": "ON",
            "value_off": "OFF",
            "value_toggle": "TOGGLE",
        }
    )
    enum = Expose.model_validate(
        {"type": "enum", "property": "mode", "access": 2, "values": ["a", "b"]}
    )
    text = Expose.model_validate({"type": "text", "property": "label", "access": 2})

    validate_write(binary, "TOGGLE")
    validate_write(enum, "b")
    validate_write(text, "hi")
    with pytest.raises(ValueError):
        validate_write(binary, "on")
    with pytest.raises(ValueError):
        validate_write(enum, "c")
    with pytest.raises(ValueError):
        validate_write(text, 1)
