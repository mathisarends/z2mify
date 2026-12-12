"""Live access to the payload properties advertised by Zigbee2MQTT."""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, JsonValue, PrivateAttr, computed_field

from z2mify.errors import CapabilityNotSupported
from z2mify.exposes import (
    CompositeExpose,
    Expose,
    ListExpose,
    NumericExpose,
    is_declared_toggle,
    validate_write,
)
from z2mify.live import LiveEntity, expect_reported


class Feature(BaseModel):
    """One MQTT property in its native units, including typed capabilities' keys."""

    model_config = ConfigDict(frozen=True)

    expose: Expose
    _live: LiveEntity = PrivateAttr(default_factory=lambda: LiveEntity(""))

    def bound(self, live: LiveEntity) -> Self:
        self._live = live
        return self

    @property
    def key(self) -> str:
        if self.expose.key is None:
            raise CapabilityNotSupported("This expose has no payload property")
        return self.expose.key

    @property
    def writable(self) -> bool:
        return self.expose.settable

    @property
    def unit(self) -> str | None:
        return self.expose.unit if isinstance(self.expose, NumericExpose) else None

    @property
    def value_min(self) -> float | None:
        return self.expose.value_min if isinstance(self.expose, NumericExpose) else None

    @property
    def value_max(self) -> float | None:
        return self.expose.value_max if isinstance(self.expose, NumericExpose) else None

    @property
    def value_step(self) -> float | None:
        return (
            self.expose.value_step if isinstance(self.expose, NumericExpose) else None
        )

    @computed_field
    @property
    def value(self) -> JsonValue:
        return self._live.values.get(self.key)

    @computed_field
    @property
    def updated_at(self) -> datetime | None:
        return self._live.updated_at.get(self.key)

    async def refresh(self) -> None:
        if not self.expose.gettable:
            raise CapabilityNotSupported(f"{self.key!r} does not support /get")
        await self._live.request([self.key])

    async def set(self, value: JsonValue, *, confirm: bool = False) -> None:
        expose = self.expose
        validate_write(expose, value)
        match expose:
            case NumericExpose(presets=()) if isinstance(value, str):
                raise ValueError(f"{self.key!r} expects a number")
            case CompositeExpose() if not isinstance(value, dict):
                raise ValueError(f"{self.key!r} expects an object")
            case ListExpose() if not isinstance(value, list):
                raise ValueError(f"{self.key!r} expects a list")
        if confirm and not expose.published:
            raise ValueError(f"{self.key!r} does not publish state for confirmation")
        payload = {self.key: value}
        toggled = (self.key,) if is_declared_toggle(expose, value) else ()
        expect = expect_reported(payload, toggled=toggled)
        await self._live.send(payload, expect=expect, confirm=confirm)
