# 🐝 z2mify

![Tests](https://github.com/mathisarends/z2mify/actions/workflows/tests.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)
![PyPI](https://img.shields.io/pypi/v/z2mify)
![License](https://img.shields.io/badge/license-MIT-informational)

A typed, async Python client for [Zigbee2MQTT](https://www.zigbee2mqtt.io/).
Find every temperature sensor, dim a group of lights or listen for a button
press. z2mify learns what each device can do from Zigbee2MQTT.

## Quickstart

You'll need Python 3.12+ and access to the MQTT broker Zigbee2MQTT uses.
Install with `uv add z2mify` or `pip install z2mify`.

Replace `homeserver` with your broker's hostname. This prints the latest
reading from each temperature sensor, then watches for changes.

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

On Windows, use `asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`
for the last line.

To see the names and capabilities on your own network, run
`uvx z2mify devices --url mqtt://homeserver`. Try the next examples inside
the `async with` block, using your own device and group names.

## Find devices and read their state

A single sensor can measure temperature, humidity and air quality. Select
devices by any combination of those capabilities, across brands and models.

```python
from z2mify import CO2, Humidity

office = z2m.devices.in_room("office")
for sensor in office.with_capability(CO2).with_capability(Humidity):
    print(sensor.name, sensor.co2.value, sensor.co2.unit, sensor.humidity.value)
```

By default, the part before the first `/` in `office/climate` gives the room.
For other naming schemes, pass `rooms={"desk_sensor": "office"}` to `Z2M`.
You can also look up a device by IEEE address to keep finding it after a
rename, e.g. `z2m.device(ieee="0x00158d0000000002")`.

```python
from z2mify import Battery

sensor = z2m.device("office/climate")
print(sensor.temperature.value, sensor.temperature.updated_at)
if sensor.has(Battery):
    print(sensor.battery.value)
```

Reads are local. z2mify merges each report into the last known state, so a
battery update leaves the temperature intact. A reading starts as `None`
until the broker replays a retained value or the device reports one.
`await sensor.refresh()` requests an update from devices that support it.
Sleeping sensors may only report when they wake up.

## Control devices and groups

Fade a desk lamp to 60% brightness and warm white over two seconds, or turn
off a whole Zigbee2MQTT group at once.

```python
lamp = z2m.device("office/desk-lamp").light
await lamp.turn_on(brightness=0.6, color_temp=2700, transition=2)
await z2m.group("downstairs").light.turn_off()
```

Brightness runs from 0 to 1. Colour temperature is in Kelvin. Groups support
the light and switch controls their members share.

```python
await z2m.device("office/desk-plug").switch.off(confirm=True)
await z2m.device("office/thermostat").climate.set_temperature(21.5)
await z2m.device("office/blinds").covers["west"].set_position(65)
await z2m.device("office/fan").fan.set_mode("auto")
print(z2m.device("office/door").lock.lock_state)
```

Use the plural form to pick an endpoint, like the west blind above or
`wall.switches["left"]`. Each device advertises its own modes, units and limits.

Commands normally return after publishing. With `confirm=True`, z2mify
waits for a matching state report. If none arrives within
`Timing.command_timeout_seconds` (five by default), it raises `CommandTimeout`.
For a lock or blind, check the device's feedback to see whether it finished moving.

A value the device doesn't accept raises `InvalidCommand` before anything is
published. Like every error z2mify defines, it is a `Z2MError`.

## Listen for events

### Button presses

Press the same button twice and you get two `Action` events, even if both
say `single`. Replaying an old MQTT message on reconnect won't trigger a press.

```python
from z2mify import Action

async for event in z2m.events(Action, room="office"):
    if isinstance(event, Action):
        print(event.device.name, event.action)
```

### Motion and light levels

A motion sensor might send `true` three times in a row.
`z2m.events(Occupancy)` tells you when the value changes.
Use `StateReported` to see all three reports.

```python
from z2mify import Illuminance, Occupancy, StateReported

async for report in z2m.events(StateReported, device="hall/motion"):
    if not isinstance(report, StateReported) or report.retained:
        continue
    if report.reading(Occupancy):
        print("Motion in the hall. Last light reading:", report.value(Illuminance))
```

`reading()` looks in this message. `value()` includes earlier readings, so
you can still get the light level when only motion was reported. Zigbee2MQTT
can include cached readings in a new message. The `retained` flag identifies
messages replayed by the broker.

All handlers and streams share one event, so `payload`, `device_state` and
`LightState.color` are read-only. Call `dict(report.payload)` for a copy you can
change or pass to `json.dumps()`.

Filter streams by `device`, `room`, `group` or `feature`. For callbacks,
`unsubscribe = z2m.on(Occupancy, handler, room="hall")` accepts a regular
or async function. Call `unsubscribe()` to stop listening.

## Work with individual properties

A thermostat may offer a calibration setting alongside its usual controls.
Use the property name from [Zigbee2MQTT's exposes](https://www.zigbee2mqtt.io/guide/usage/exposes.html)
to inspect or change it in the device's own units.

```python
thermostat = z2m.device("office/thermostat")
for key, feature in thermostat.features.items():
    print(key, feature.value, feature.unit)

if thermostat.has_feature("offset"):
    offset = thermostat.feature("offset")
    if offset.writable:
        await offset.set(0.5)
```

Use `z2m.events(feature="offset")` for every report containing that key,
or `z2m.events(ValueChanged, feature="offset")` for changes to the value.

## Keep a service connected

Entering `async with Z2M(...)` waits for the device list. If your service can
start before the broker, set `ready_timeout_seconds=None` to keep retrying.
`Timing` also holds the command and sync timeouts and the reconnect delays.

Use `mqtts://` for TLS and set `base_topic` if you changed it in Zigbee2MQTT.
Pass `Credentials` if your broker needs a login; they take precedence over a
username or password in the URL.

```python
from z2mify import Credentials, Timing

async with Z2M(
    "mqtts://homeserver",
    credentials=Credentials(username="z2mify", password=broker_password),
    timing=Timing(ready_timeout_seconds=None),
) as z2m:
    print("Broker connected:", z2m.connected)
    print("Zigbee2MQTT online:", z2m.bridge_online)
```

z2mify reconnects automatically. The broker can be online while Zigbee2MQTT
is offline, so check `bridge_online` before relying on cached readings or
device availability. It starts as `None` until the bridge reports.

For `await z2m.sync()` and reconnects, allow the client to publish and
subscribe to `z2mify/sync/<client_id>`. The broker echoes a marker there.
When `sync()` returns, z2mify has processed messages ahead of that marker
and run their synchronous callbacks. Async callbacks may still be running.

## Test without hardware

`FakeZ2M` lets you send sensor reports and inspect the commands your code
publishes, all in memory.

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

Already have a recording? Feed raw MQTT payloads and their timestamps to
`Decoder` to replay it offline. Include `zigbee2mqtt/bridge/devices` so the
decoder knows how to interpret each device's reports.

```python
from z2mify import Decoder

decoder = Decoder()
for topic, payload, retained, at in recording:
    for event in decoder.feed(topic, payload, at=at, retained=retained):
        print(event.at, event.type)
```

## Scope

z2mify provides access to Zigbee2MQTT devices, state, events and commands.
Your application handles presence logic, automations, schedules, history and
end-user interfaces. Pairing, firmware updates and renaming stay in Zigbee2MQTT.

[Vision](VISION.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
