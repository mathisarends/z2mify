from typing import Literal

import pytest
from pydantic import JsonValue

from z2mify import LightState


def _light_state(color: dict[str, JsonValue] | None) -> LightState:
    return LightState(is_on=True, brightness=0.5, color_temp=None, color=color)


def test_read_only_color_is_a_copy_that_compares_and_serializes_like_a_dict() -> None:
    color: dict[str, JsonValue] = {"x": 0.3, "y": 0.4}
    state = _light_state(color)
    color["x"] = 0.9

    expected = {"x": 0.3, "y": 0.4}
    assert state.color == expected
    assert state == _light_state({"x": 0.3, "y": 0.4})
    assert state != _light_state({"x": 0.9, "y": 0.4})
    assert type(state.model_dump()["color"]) is dict
    assert state.model_dump(mode="json")["color"] == expected
    assert LightState.model_validate_json(state.model_dump_json()) == state


def test_light_without_color_keeps_none_in_json() -> None:
    state = _light_state(None)

    assert state.model_dump(mode="json")["color"] is None
    assert LightState.model_validate_json(state.model_dump_json()) == state


@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_read_only_color_keeps_the_json_schema_of_an_optional_object(
    mode: Literal["validation", "serialization"],
) -> None:
    schema = LightState.model_json_schema(mode=mode)
    assert schema["properties"]["color"] == {
        "anyOf": [
            {
                "additionalProperties": {"$ref": "#/$defs/JsonValue"},
                "type": "object",
            },
            {"type": "null"},
        ],
        "title": "Color",
    }
