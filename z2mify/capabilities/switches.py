from typing import Literal

from pydantic import JsonValue, computed_field

from z2mify.capabilities.capability import Capability, CapabilityType
from z2mify.capabilities.values import is_on
from z2mify.live import expect_value


class Switch(Capability):
    type: Literal[CapabilityType.SWITCH] = CapabilityType.SWITCH

    key: str
    value_on: JsonValue = "ON"
    value_off: JsonValue = "OFF"
    value_toggle: JsonValue = None

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key,)

    @computed_field
    @property
    def value(self) -> bool | None:
        return is_on(self._raw(self.key), self.value_on, self.value_off)

    @property
    def is_on(self) -> bool | None:
        return self.value

    async def on(self, *, confirm: bool = False) -> None:
        await self._send(self.value_on, confirm=confirm)

    async def off(self, *, confirm: bool = False) -> None:
        await self._send(self.value_off, confirm=confirm)

    async def toggle(self, *, confirm: bool = False) -> None:
        if self.value_toggle is not None and not confirm:
            await self._send(self.value_toggle, confirm=False)
        else:
            wanted = self.value_off if self.is_on else self.value_on
            await self._send(wanted, confirm=confirm)

    async def _send(self, wanted: JsonValue, *, confirm: bool) -> None:
        key = self._require_writable(self.key, self.access)
        await self._live.send(
            {key: wanted}, expect={key: expect_value(wanted)}, confirm=confirm
        )
