import argparse
import asyncio
import json
import os
import sys
from collections.abc import Coroutine, Sequence
from typing import Any

from pydantic import BaseModel

from z2mify.capabilities import Capability, NumericSensor
from z2mify.client import Z2M, Timing
from z2mify.device import Device
from z2mify.errors import Z2MError


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    timing = Timing(ready_timeout_seconds=args.timeout)
    client = Z2M(args.url, base_topic=args.base_topic, timing=timing)
    try:
        output = _run(_devices(client, as_json=args.json, include_all=args.all))
    except Z2MError as error:
        print(f"z2mify: {error}", file=sys.stderr)
        return 1
    print(output)
    return 0


# smelt: ignore[visibility/prefer-private-symbol] -- Callers render the listing for a client session they own.
async def render_devices(
    z2m: Z2M,
    *,
    as_json: bool = False,
    include_all: bool = False,
) -> str:
    devices = [d for d in z2m.devices if include_all or not d.is_coordinator]
    if as_json:
        entries = [d.model_dump(mode="json") for d in devices]
        return json.dumps(entries, indent=2, ensure_ascii=False)
    return "\n".join(_describe(device) for device in devices) or "No devices."


async def _devices(client: Z2M, *, as_json: bool, include_all: bool) -> str:
    async with client:
        return await render_devices(client, as_json=as_json, include_all=include_all)


def _describe(device: Device) -> str:
    flags = [
        _availability(device),
        device.room and f"room {device.room}",
        not device.usable and "not usable",
    ]
    header = f"{device.name}  ({', '.join(str(f) for f in flags if f)})"
    product = " ".join(p for p in (device.vendor, device.model) if p)
    lines = [header, f"  {product or device.type}  {device.ieee}"]
    lines.extend(f"  {c.name}: {_value(c)}" for c in device.capabilities)
    if device.raw_features:
        lines.append(f"  raw: {', '.join(r.name for r in device.raw_features)}")
    return "\n".join(lines)


def _availability(device: Device) -> str:
    match device.available:
        case True:
            return "online"
        case False:
            return "offline"
        case None:
            return "availability unknown"


def _value(capability: Capability) -> str:
    value = capability.value
    if isinstance(value, BaseModel):
        shown = {k: v for k, v in value.model_dump().items() if v is not None}
        return ", ".join(f"{k}={v}" for k, v in shown.items()) or "-"
    if value is None:
        return "-"
    unit = capability.unit if isinstance(capability, NumericSensor) else None
    return f"{value} {unit}" if unit else str(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="z2mify",
        description="A debug listing of devices, capabilities and rooms.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    devices = commands.add_parser(
        "devices", help="list devices, capabilities and rooms"
    )
    devices.add_argument(
        "--url",
        default=os.environ.get("Z2MIFY_URL", "mqtt://localhost:1883"),
        help="broker URL (env Z2MIFY_URL, default mqtt://localhost:1883)",
    )
    devices.add_argument(
        "--base-topic",
        default=os.environ.get("Z2MIFY_BASE_TOPIC", "zigbee2mqtt"),
        help="Zigbee2MQTT base topic (env Z2MIFY_BASE_TOPIC)",
    )
    devices.add_argument(
        "--timeout", type=float, default=10.0, help="seconds to wait for Zigbee2MQTT"
    )
    devices.add_argument("--json", action="store_true", help="print JSON")
    devices.add_argument("--all", action="store_true", help="include the coordinator")
    return parser


def _run(coroutine: Coroutine[Any, Any, str]) -> str:
    on_windows = sys.platform == "win32"
    loop_with_add_reader = asyncio.SelectorEventLoop if on_windows else None
    return asyncio.run(coroutine, loop_factory=loop_with_add_reader)
