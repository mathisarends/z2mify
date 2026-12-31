# 🐝 z2mify

![Tests](https://github.com/mathisarends/z2mify/actions/workflows/tests.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)
![PyPI](https://img.shields.io/pypi/v/z2mify)
![License](https://img.shields.io/badge/license-MIT-informational)

A typed, async Python client for [Zigbee2MQTT](https://www.zigbee2mqtt.io/).
Find every temperature sensor, dim a group of lights or listen for a button
press.

## Quickstart

You need Python 3.12+ and Zigbee2MQTT's MQTT broker, here `homeserver`.

```bash
uv add z2mify  # or: pip install z2mify
```

```python
import asyncio

from z2mify import Z2M, Temperature, ValueChanged


async def main() -> None:
    async with Z2M("mqtt://homeserver") as z2m:
        for sensor in z2m.devices.with_capability(Temperature):
            print(sensor.name, sensor.temperature.value, sensor.temperature.unit)

        async for event in z2m.events(Temperature):
            if isinstance(event, ValueChanged):
                print(f"{event.device.name} changed from {event.old} to {event.new}")


asyncio.run(main())
```

```text
kitchen/window 19.0 °C
office/climate 21.5 °C
office/climate changed from 21.5 to 22.0
```

On Windows, end with
`asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`.

List your own devices and their capabilities:

```bash
uvx z2mify devices --url mqtt://homeserver
```

The next examples run inside the `async with` block.

## Find devices and read their state

Select devices by capability, across brands and models.

```python
from z2mify import CO2, Humidity

office = z2m.devices.in_room("office")
for sensor in office.with_capability(CO2).with_capability(Humidity):
    print(sensor.name, sensor.co2.value, sensor.co2.unit, sensor.humidity.value)
```

The part before the first `/` in `office/climate` is the room. For other names,
pass `rooms={"desk_sensor": "office"}` to `Z2M`.

```python
from z2mify import Battery

sensor = z2m.device("office/climate")
sensor = z2m.device(ieee="0x00158d0000000002")  # still works after a rename
print(sensor.temperature.value, sensor.temperature.updated_at)
if sensor.has(Battery):
    print(sensor.battery.value)
```

Reads return the last known state, or `None` before the first report.
`await sensor.refresh()` requests an update if the device supports it. Sleeping
sensors may only report when they wake up.

## Control devices and groups

```python
lamp = z2m.device("office/desk-lamp").light
await lamp.turn_on(brightness=0.6, color_temp=2700, transition=2)
await z2m.group("downstairs").light.turn_off()
```

Brightness runs from 0 to 1, colour temperature is in Kelvin. Groups support
the light and switch controls all members share.

```python
await z2m.device("office/desk-plug").switch.off(confirm=True)
await z2m.device("office/thermostat").climate.set_temperature(21.5)
await z2m.device("office/blinds").covers["west"].set_position(65)
await z2m.device("office/fan").fan.set_mode("auto")
print(z2m.device("office/door").lock.lock_state)
```

With `confirm=True`, a command waits for a matching state report and raises
`CommandTimeout` after five seconds. The report doesn't prove that a lock or
blind finished moving. Values the device doesn't accept raise `InvalidCommand`
before publishing. Every z2mify error is a `Z2MError`.

## Listen for events

Every button press is an `Action`. Messages replayed on reconnect are not.

```python
from z2mify import Action

async for event in z2m.events(Action, room="office"):
    if isinstance(event, Action):
        print(event.device.name, event.action)  # "single", even twice in a row
```

`z2m.events(Occupancy)` yields changes, `StateReported` every report.

```python
from z2mify import Illuminance, Occupancy, StateReported

async for report in z2m.events(StateReported, device="hall/motion"):
    if not isinstance(report, StateReported) or report.retained:
        continue
    if report.reading(Occupancy):
        print("Motion in the hall. Last light reading:", report.value(Illuminance))
```

`reading()` looks in this message, `value()` also in earlier ones. `retained`
marks broker replays, but any message can contain readings Zigbee2MQTT cached.
Payloads are read-only. Copy them with `dict(report.payload)`, also for
`json.dumps()`.

Filter by `device`, `room`, `group` or `feature`, also for callbacks:

```python
unsubscribe = z2m.on(Occupancy, handler, room="hall")  # regular or async handler
reports = z2m.events(feature="offset")  # every report with this property
changes = z2m.events(ValueChanged, feature="offset")
```

## Work with individual properties

Use the name from
[Zigbee2MQTT's exposes](https://www.zigbee2mqtt.io/guide/usage/exposes.html)
and the device's own units.

```python
thermostat = z2m.device("office/thermostat")
for key, feature in thermostat.features.items():
    print(key, feature.value, feature.unit)

if thermostat.has_feature("offset"):
    offset = thermostat.feature("offset")
    if offset.writable:
        await offset.set(0.5)
```

## Keep a service connected

z2mify reconnects automatically. `Timing` holds all timeouts and reconnect
delays, and `Credentials` override a login in the URL.

```python
from z2mify import Credentials, Timing

async with Z2M(
    "mqtts://homeserver",  # TLS
    base_topic="zigbee2mqtt",  # as configured in Zigbee2MQTT
    credentials=Credentials(username="z2mify", password=broker_password),
    # Entering waits for the device list; None retries until the broker is up.
    timing=Timing(ready_timeout_seconds=None),
) as z2m:
    print("Broker connected:", z2m.connected)
    print("Zigbee2MQTT online:", z2m.bridge_online)
```

Check `bridge_online` before relying on cached readings: Zigbee2MQTT can be
offline while the broker is up. It is `None` until the bridge reports.

`await z2m.sync()` returns once earlier messages are processed, though async
callbacks may still run. For `sync()` and reconnects, allow the client to
publish and subscribe to `z2mify/sync/<client_id>`.

## Test without hardware

`FakeZ2M` sends reports and records commands in memory.

```python
from z2mify.testing import FakeZ2M, switch


async def test_desk_plug() -> None:
    fake = FakeZ2M()
    fake.add_device("office/desk-plug", exposes=[switch()])

    async with fake.client() as z2m:
        plug = z2m.device("office/desk-plug")
        await fake.report(plug.name, {"state": "ON"})
        assert plug.switch.is_on

        await plug.switch.off(confirm=True)
        assert plug.switch.is_on is False

    assert fake.commands == [("office/desk-plug", "set", {"state": "OFF"})]
```

`Decoder` replays recorded MQTT payloads, which must include
`zigbee2mqtt/bridge/devices`.

```python
from z2mify import Decoder

decoder = Decoder()
for topic, payload, retained, at in recording:
    for event in decoder.feed(topic, payload, at=at, retained=retained):
        print(event.at, event.type)
```

## Scope

Presence logic, automations, schedules, history and user interfaces belong in
your application. Pairing, firmware updates and renaming stay in Zigbee2MQTT.

[Vision](VISION.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
