import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

_FIXTURES = Path(__file__).parent / "fixtures"

AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def load_fixture(name: str) -> Any:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def bridge_devices() -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = load_fixture("bridge_devices.json")
    return devices


@pytest.fixture
def bridge_groups() -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = load_fixture("bridge_groups.json")
    return groups
