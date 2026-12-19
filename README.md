# 🐝 z2mify

![Tests](https://github.com/mathisarends/z2mify/actions/workflows/tests.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)
![PyPI](https://img.shields.io/pypi/v/z2mify)
![License](https://img.shields.io/badge/license-MIT-informational)

Typed async Python client for [Zigbee2MQTT](https://www.zigbee2mqtt.io/). It
answers four questions and nothing more: which devices exist, what state they
are in, what is happening right now, and what can be controlled.

Devices, groups and capabilities come from Zigbee2MQTT itself, never from a
local config file, and devices are typed by what they expose. An Aqara climate
sensor is simply `Temperature + Humidity + Pressure + Battery`, so new hardware
works without code changes.

## Installation

Requires Python 3.12+ and a broker that Zigbee2MQTT publishes to.

```bash
uv add z2mify
# or: pip install z2mify
```

## Quickstart

```python
import asyncio

from z2mify import Z2M, Humidity, Occupancy


async def main() -> None:
    async with Z2M("mqtt://homeserver") as z2m:
        climate = z2m.device("office/climate")
        print(climate.temperature.value, climate.humidity.value, climate.available)

        for sensor in z2m.devices.with_capability(Humidity):
            print(sensor.name, sensor.room, sensor.humidity.value)

        await z2m.device("office/desk-plug").switch.off()

        async for event in z2m.events(Occupancy, room="office"):
            print(event.device.name, event.old, event.new)


asyncio.run(main())
```

On Windows, aiomqtt needs a selector event loop:
`asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`.

## Connecting

`Z2M` is the only entry point. Entering it connects, subscribes and waits until
Zigbee2MQTT's device registry is loaded, so you never see an empty client.
Without a context manager, use `await z2m.connect()` and `await z2m.close()`.

| Option | Default | Notes |
| --- | --- | --- |
| `url` | `mqtt://localhost:1883` | `mqtt://` or `mqtts://` (TLS), credentials allowed in the URL |
| `base_topic` | `zigbee2mqtt` | Must match Zigbee2MQTT's `mqtt.base_topic` |
| `username` / `password` | none | Override URL credentials |
| `client_id` | `z2mify-<random>` | Unique per process |
| `ready_timeout` | 10 s | Max wait for `bridge/devices`, else `NotReady`; `None` waits and retries |
| `rooms` | naming convention | See [Rooms](#rooms) |
| `command_timeout` | 5 s | How long `confirm=True` waits |
| `sync_timeout` | 5 s | Maximum round trip for `await z2m.sync()` |
| `clock` | current UTC time | Stamps events and state, e.g. a virtual clock |
| `transport` | MQTT via aiomqtt | Replaces the broker connection, see below |

By default the first connection fails right away when the broker is
unreachable, which suits scripts. A service that may start before the broker or
Zigbee2MQTT passes `ready_timeout=None`: entering then retries with the same
backoff and waits until the device registry is there. Wrap it in
`asyncio.timeout()` to set a limit of your own.

Lost connections are retried with exponential backoff. Set the initial and
maximum delay in seconds with `reconnect_backoff=(1.0, 30.0)` (the default). After a
reconnect the registry and state refresh from retained messages, and the event
stream reports `ConnectionLost` and `ConnectionRestored`. Until the broker has
replayed them, devices and state still show what was known before the outage;
`Resynced` follows once they are current again.

z2mify recognises the end of that replay by a message it sends to itself, so the
broker account needs permission to publish and subscribe to
`z2mify/sync/<client_id>`. An account that may only read still works: z2mify
logs a warning, `sync()` times out, and `Resynced` follows `sync_timeout`
seconds after a reconnect without that proof.

`z2m.connected` is about the broker. Zigbee2MQTT itself can stop or crash while
the broker stays up; then no reports arrive, but cached values and device
availability keep their last state. `z2m.bridge_online` follows Zigbee2MQTT's
retained `bridge/state` (`None` until it is known and while the broker is
unreachable), and `BridgeStateChanged` reports every change, including the
first report after a reconnect.

While `bridge_online` is `False`, `device.available` is the last value
Zigbee2MQTT published, not a current one. Zigbee2MQTT publishes the
availability of every device again when it starts, but not when only its own
broker connection drops and returns. z2mify therefore keeps the last value
instead of guessing; code that must not trust devices while the bridge is down
combines `bridge_online` and `available` itself.

`transport` replaces the broker connection; `url`, `username` and `password`
are then ignored. Its types live in `z2mify.transport`, which is public API: a
`Transport` opens a `Session`, which subscribes, publishes and yields
`Message`s. `MqttTransport` is the default that `url` builds; construct it
yourself to keep one configured connection:

```python
from z2mify.transport import BrokerAddress, MqttTransport

transport = MqttTransport(BrokerAddress.parse("mqtts://homeserver"), client_id="hub")
async with Z2M(transport=transport) as z2m:
    ...
```

`FakeZ2M` from `z2mify.testing` is a `Transport` too, so code that takes a
`Transport` runs against the in-memory broker in tests.

## Devices and capabilities

```python
z2m.devices  # DeviceCollection
z2m.devices.with_capability(Temperature)  # skips coordinator and unsupported devices
z2m.devices.in_room("office")
z2m.device("office/climate")  # by friendly name
z2m.device(ieee="0x00158d0000000002")  # by IEEE address, survives renames
z2m.groups, z2m.group("living_room")
z2m.rooms()
```

Capabilities are attributes in snake_case. Reading one a device lacks raises
`CapabilityNotSupported`; `device.has(Temperature)` checks first.

| Capability | Attribute | Value | Access |
| --- | --- | --- | --- |
| `Temperature` | `temperature` | `float` °C | read |
| `Humidity` | `humidity` | `float` % | read |
| `Pressure` | `pressure` | `float` hPa | read |
| `CO2` | `co2` | `float`, CO₂ | read |
| `VOC` / `VOCIndex` | `voc` / `voc_index` | `float`, concentration / index | read |
| `PM25` / `PM10` | `pm25` / `pm10` | `float`, particulate matter | read |
| `SoilMoisture` | `soil_moisture` | `float`, soil moisture | read |
| `WaterLeak` / `Smoke` | `water_leak` / `smoke` | `bool` | read |
| `CarbonMonoxide` / `Gas` | `carbon_monoxide` / `gas` | `bool`, alarm flags | read |
| `BatteryLow` / `Tamper` | `battery_low` / `tamper` | `bool` | read |
| `Occupancy` | `occupancy` | `bool`, motion (PIR) | read |
| `Presence` | `presence` | `bool`, presence (mmWave radar) | read |
| `Illuminance` | `illuminance` | `float` lx | read |
| `Contact` | `contact` | `bool`, `True` = closed | read |
| `Battery` | `battery` | `int` % | read |
| `LinkQuality` | `link_quality` | `int` 0–255 | read |
| `Switch` | `switch` / `switches` | `bool` | read/write |
| `Light` | `light` / `lights` | `LightState` | read/write |
| `Climate` | `climate` / `climates` | `ClimateState` | per property |
| `Cover` | `cover` / `covers` | `CoverState` | per property |
| `Fan` | `fan` / `fans` | `FanState` | per property |
| `Lock` | `lock` / `locks` | `LockState` | per property |
| `PowerMeter` | `power_meter` | `PowerReading` (W, kWh, V, A) | read |

Air quality readings are independent. For instance, use
`z2m.devices.with_capability(CO2).with_capability(Humidity)` to find devices
that report both. Check each sensor's `unit` before comparing readings.
Numeric gas concentrations remain available via `device.feature(key)`.

Every capability has a `type` (`CapabilityType.TEMPERATURE`, …), and
`AnyCapability` is their discriminated union. Zigbee2MQTT's raw exposes are
typed the same way (`NumericExpose`, `BinaryExpose`, `LightExpose`, … on an
`ExposeType` enum), with `UnknownExpose` for types z2mify does not know yet.

Units, ranges and enum values come from the expose and stay on the capability,
for example `lamp.light.brightness_range == (0, 254)`, whose bounds are also
available as `.low` and `.high`. `brightness_range` counts device steps,
`color_temp_range` mireds and `kelvin_range` Kelvin. Multi-endpoint devices get
one capability per endpoint: `wall.switches["left"]`. Exposes without a typed
capability are kept in `device.raw_features`, so nothing is lost. An expose that
does not follow Zigbee2MQTT's schema is logged and left out; the rest of the
device keeps working.

### Thermostats and HVAC

```python
from z2mify import Climate

for device in z2m.devices.with_capability(Climate):
    for endpoint, climate in device.climates.items():
        print(device.name, endpoint, climate.local_temperature, climate.running_state)

thermostat = z2m.device("office/thermostat").climate
await thermostat.set_temperature(21.5, confirm=True)
await thermostat.set_mode("heat")
```

`target_temperature` and `set_temperature()` use the advertised
`occupied_heating_setpoint` or `current_heating_setpoint` in device units.
Check `climate.heating_setpoint` for the unit, limits, step and write access.
Cooling has its own `cooling_temperature` and `set_cooling_temperature()`.
Modes, presets and fan modes come from `mode_expose`, `preset_expose` and
`fan_mode_expose`. Use `set_mode()`, `set_preset()` and `set_fan_mode()` for
the controls present on your device. Unsupported or read-only controls
raise `CapabilityNotWritable`.

`z2m.events(Climate)` delivers changes with `ClimateState` snapshots.
Individual properties still produce `RawFeature` changes. Use
`device.feature(key)` for extra controls such as calibration. A thermostat's
`local_temperature` stays distinct from a standalone `Temperature` sensor.

### Covers, fans and locks

```python
shade = z2m.device("office/blinds").covers["west"]
await shade.set_position(65, confirm=True)
await shade.set_tilt(15)

fan = z2m.device("office/fan").fan
await fan.on()
await fan.set_mode("auto")

door = z2m.device("office/door").lock
print(door.is_locked, door.lock_state)
```

Each endpoint uses its own advertised controls and native units.

- `Cover` supports `open()`, `close()`, `stop()` where advertised, position and
  tilt. Binary covers use their declared open and close values.
- `Fan` supports `on()`, `off()`, `set_mode()` and `set_speed()`. Some fans
  only expose a mode or a numeric speed.
- `Lock` provides `lock()` and `unlock()`. `is_locked` reads the binary state.
  `lock_state` reports separate feedback such as `not_fully_locked`.

With `confirm=True`, commands wait for a matching property report. A
matching command state alone does not establish that physical movement
finished. Check the relevant feedback property when available. `stop()` waits
for the cover's next `state` report, because a stopped cover reports where it
stands as `OPEN` or `CLOSE`.

These controls also support `events(Cover)`, `events(Fan)` and `events(Lock)`.
Individual properties remain available as `RawFeature` changes. Group
controls are limited to shared switches and lights.

### Access any advertised property

`device.exposes` contains the typed tree of [Zigbee2MQTT's
exposes](https://www.zigbee2mqtt.io/guide/usage/exposes.html). `device.features`
maps each MQTT property to a live `Feature`, including properties already
covered by typed capabilities. Use the actual payload key, such as
`state_right`. A composite like `color` is one property with an object value.
Its nested `x` and `y` are not separate MQTT properties.

```python
from z2mify import StateReported

for device in z2m.devices.with_feature("co2"):
    co2 = device.feature("co2")
    print(device.name, co2.value, co2.unit, co2.updated_at)

if lamp.has_feature("brightness"):
    level = lamp.feature("brightness")
    print(level.value_min, level.value_max, level.value_step)
    if level.writable:
        await level.set(127, confirm=True)  # native Zigbee2MQTT units
    if level.expose.gettable:
        await level.refresh()  # /get for just this key

async for report in z2m.events(feature="co2", room="office"):
    if isinstance(report, StateReported):
        print(report.payload["co2"])
```

`feature.expose` includes the property's access flags, enum choices, presets
and other type-specific metadata. Missing keys raise `CapabilityNotSupported`.
Use `device.set()` for unadvertised commands. Write-only features cannot
confirm a command. Composite and list writes check the outer container type.

`feature=` on `events()` and `on()` selects `StateReported` messages
containing the given key, even for repeated, null or unadvertised values.
Combine it with device, room or group filters.

To follow only the changes of a property, add `ValueChanged`. This works for
every advertised key, with or without a typed capability:

```python
async for change in z2m.events(ValueChanged, feature="formaldehyd"):
    if isinstance(change, ValueChanged):
        print(change.device.name, change.old, change.new)
```

A control such as `Light` or `Climate` has one value for all its properties, so
each change of that value matches all of its keys. Pass `RawFeature` instead of
`ValueChanged` to leave the controls out, as in
`events(RawFeature, feature="local_temperature")`.
`events(Action, feature="action_left")` selects the gestures of one property.

## State

z2mify caches the last known state, so reads are synchronous and never hit the
network. Partial reports are merged.

```python
climate.temperature.value  # None until reported
climate.temperature.updated_at
climate.available  # None when Zigbee2MQTT availability is off
climate.last_seen
climate.state  # frozen snapshot; climate.state.raw is the merged dict
await climate.refresh()  # /get for every gettable property
```

Many battery-powered devices sleep and ignore `refresh()`. State after startup
comes from retained messages if Zigbee2MQTT publishes them (`retain: true` per
device); otherwise it fills with the next report.

All models are frozen Pydantic models; `device.model_dump(mode="json")`
includes current values, so CLIs and agents can print them directly.

## Events

```python
async for event in z2m.events(Occupancy, room="office"):
    ...

unsubscribe = z2m.on(Contact, handler)  # sync or async handler
```

| Event | Emitted when |
| --- | --- |
| `StateReported` | a device publishes a state message (`device`, `payload`, `changed`, `at`) |
| `Action` | a live report contains a nonempty action, including repeats |
| `ValueChanged` | a capability value changes (`device`, `capability`, `old`, `new`, `at`) |
| `AvailabilityChanged` | a device goes online or offline |
| `DeviceAdded` / `DeviceRemoved` / `DeviceRenamed` | the registry changes |
| `DeviceUpdated` | a known device changes otherwise, e.g. gains capabilities |
| `ConnectionLost` / `ConnectionRestored` | the broker connection drops (`reason`) or returns |
| `Resynced` | the broker replayed the retained messages after a reconnect |
| `BridgeStateChanged` | Zigbee2MQTT itself goes online or offline (`online`) |
| `MessageSkipped` | a message or an entry in it is malformed and left out (`topic`, `error`) |

Every state message gives one `StateReported` first, then one `ValueChanged`
per capability whose value it changed, followed by any `Action` events.
Use `StateReported` when a decision
needs several values of the same message, or every report even if nothing
changed, like an occupancy sensor that repeats `true` for each movement:

```python
async for report in z2m.events(StateReported, device="hall/motion"):
    if report.retained or not report.reading(Occupancy):
        continue
    if (report.value(Illuminance) or 0) < 30:
        await z2m.group("hall").light.turn_on()
```

- `report.reading(kind, endpoint=None)` decodes a binary or numeric sensor
  from this message's `payload`, using its exposed key and values. It returns
  `None` if the reading is absent or invalid. `report.contains(kind, endpoint=None)`
  checks for the key, so it stays true even for an invalid value such as `null`.
- `report.value(kind, endpoint=None)` reads the merged state just after this
  message. A message with only a light level can still have a previous
  `value(Occupancy)`, while `reading(Occupancy)` is `None`.
- `report.value_updated_at(kind, endpoint=None)` gives the timestamp of that
  sensor's last report in the snapshot. It uses the message's `last_seen`
  when available and otherwise the reception time. Replayed or cached values
  may have been measured much earlier.
- `report.changed` names the capabilities whose values changed. A repeated
  `occupancy: true` gives `reading(Occupancy) is True` again without adding
  `"occupancy"` to `changed`.

Zigbee2MQTT publishes the device's whole cached state by default
(`advanced.cache_state`). Even a reading in the payload can be an older
measurement.

`StateReported`, `ValueChanged` and `AvailabilityChanged` carry `retained`. It is `True` when
the broker replayed a retained message, as it does on every (re)connect, so the
value may be hours old: a retained `occupancy: true` does not mean someone
just moved. The state cache takes retained values like any other.

Device events carry `device_state`, the device's state right after the event,
so a queued event still shows the values it was emitted with. Serialized device
and capability fields use the same snapshot. `event.device` is the live device:
it reads the current state and sends commands.

Zigbee2MQTT lists a joining device before its interview finishes. `DeviceAdded`
then carries a device without capabilities, and `DeviceUpdated` follows once
they are known. Handle both to notice every device with a capability. A
`Device` you kept from before shows its old metadata and capabilities, so
replace it with `event.device`.

Filter with capability or event classes as positional arguments, and with
`device=`, `room=`, `group=` and `event=`. Filters combine with AND.
Capability filters select `ValueChanged` events only. Each stream has its own
bounded queue (`maxsize=1000`); on overflow the oldest events are dropped, so a
slow consumer never blocks the client.

Streams yield `AnyEvent`, a union discriminated on `event.type`, so `match`
dispatches on it and type checkers narrow each case. Event fields also
match positionally:

```python
async for event in z2m.events(device="office/climate"):
    match event:
        case ValueChanged(device, Temperature(unit=unit), old, new):
            print(f"{device.name}: {old} -> {new} {unit}")
        case AvailabilityChanged(device, available):
            print(device.name, "online" if available else "offline")
        case ConnectionLost() | ConnectionRestored() | Resynced():
            print(event.type)
```

New versions can add event types. End a `match` with `case _` to ignore them, or
with `assert_never` to have the type checker point them out on an upgrade.

Events round-trip through JSON with `TypeAdapter(AnyEvent)`, so they can be
sent to another process or an agent.

### Buttons, remotes and dials

```python
from z2mify import Action

async for event in z2m.events(Action, room="office"):
    match event:
        case Action(device, action):
            print(device.name, event.endpoint, action, event.payload)
```

Each nonempty string in a live `action` property or an advertised action
endpoint produces an event. Two consecutive `single` reports give two actions.
The event carries the actual property `key` and this message's `payload`,
including any parameters. Empty resets and retained replays do not trigger
actions. The original reports and raw property changes remain available.
Use `Action` for gestures, since the merged device state can still contain
the previous gesture.

### Waiting for earlier reports

Use `await z2m.sync()` before acting on state collected by synchronous
`on()` handlers. Each call publishes a unique, non-retained marker and waits
for its echo in the current session. This costs one broker round trip and
requires permission to publish and subscribe to `z2mify/sync/<client_id>`,
the same topic used on [connect](#connecting).

When the call returns, z2mify has processed messages preceding that echo in
the incoming stream and called the matching synchronous handlers. Traffic
after the marker can continue. Async handlers and downstream queues may
still be busy. Messages in flight from other publishers and reports buffered
until device discovery can arrive later.

Concurrent calls wait for their own markers. A call to `sync()` never emits
`Resynced`. A missing or lost connection (including `close()`) raises
`ConnectionFailed`. A new session cannot complete an old call. The wait
raises `SyncTimeout` after `sync_timeout` seconds. Cancelling a call propagates
`asyncio.CancelledError` and leaves the session and other calls running.
On reconnect, if the replay marker fails to return within `sync_timeout`,
the client closes that session and reconnects with a new marker, unless the
broker never echoed a marker before.

## Commands

```python
await plug.switch.off()
await lamp.light.turn_on(brightness=0.6, color_temp=2700, transition=2)
await lamp.light.turn_on(color="#ff8800")
await z2m.group("living_room").light.turn_off()
await device.set({"state_l2": "ON"})  # raw payload
```

The API uses friendly units for commands and `LightState`: brightness is 0.0–1.0
and color temperature is in Kelvin; z2mify converts to Zigbee2MQTT's 0–254 and
mireds. `transition` is in seconds, and `color` is `"#rrggbb"` or a CIE `(x, y)`
pair. Values are checked against the expose before anything is published, so
invalid input raises `ValueError` locally. Commands are fire-and-forget;
`confirm=True` waits until the state topic reflects the change and raises
`CommandTimeout` otherwise. In a raw payload, options that are never reported,
such as `transition`, do not hold up the confirmation. A payload of write-only
properties raises `ValueError` with `confirm=True`. Groups offer the controls
all their members share.

## Rooms

Zigbee2MQTT has no rooms, so z2mify uses a convention: the part of the friendly
name before the first `/` is the room. `office/climate` is in `office`; a name
without `/` has no room. Override it with a mapping keyed by IEEE address or
friendly name, or with a callable:

```python
Z2M(url, rooms={"0x00158d0000000002": "study"})
Z2M(url, rooms=lambda device: lookup(device.ieee))
```

Rooms are labels only; there is no room-level state.

## Testing your code

`z2mify.testing.FakeZ2M` is an in-memory broker that behaves like
Zigbee2MQTT. It keeps retained messages, obeys `/set` and answers `/get`.
Use `FakeZ2M(cache_state=False)` for bridges with `advanced.cache_state`
disabled. Each `report()` then publishes only its supplied fields. The fake
still maintains the merged device state for `state()` and `/get`.

It can also misbehave: `drop_connections()` closes every session,
`online = False` makes new connections fail with `ConnectionFailed`,
`set_bridge_state(online=False)` reports Zigbee2MQTT itself as stopped, and
`FakeZ2M(respond_to_commands=False)` records commands without obeying them.
After a raw `publish()`, `await fake.settle()` waits until every client has
processed it.

```python
from z2mify.testing import FakeZ2M, numeric, switch


async def test_turns_off_the_heater() -> None:
    fake = FakeZ2M()
    fake.add_device("office/climate", exposes=[numeric("temperature", unit="°C")])
    fake.add_device("office/heater", exposes=[switch()], type="Router")

    async with fake.client() as z2m:
        await fake.report("office/climate", {"temperature": 24.0})
        await my_rule(z2m)

    assert fake.commands == [("office/heater", "set", {"state": "OFF"})]
```

## Replaying recorded traffic

`Decoder` is the synchronous core of `Z2M`: it turns Zigbee2MQTT messages into
the same devices, state and events, without a broker and without reading the
clock. Feed it recorded messages with their own timestamps and the same
recording always produces the same events, so behaviour over hours of traffic
can be tested in milliseconds.

```python
from z2mify import Decoder

decoder = Decoder()  # base_topic= and rooms= as on Z2M
for topic, payload, retained, at in recording:  # payload is the raw MQTT bytes
    for event in decoder.feed(topic, payload, at=at, retained=retained):
        handle(event)

decoder.device("office/climate").temperature.value
```

A recording needs `bridge/devices`, because capabilities come from the exposes
listed there. The decoder buffers reports from unknown devices and replays them
in arrival order when the devices are discovered. Use `Z2M` or `FakeZ2M` to send
commands.

## Debug command

```bash
uvx z2mify devices --url mqtt://homeserver
uvx z2mify devices --json
```

## Scope

z2mify is access only. Presence logic (debouncing, timeouts, combining
sensors), automations, schedules, history, network administration (pairing,
OTA, renaming), end-user CLIs and other backends (ZHA, deCONZ, Home Assistant)
belong in the applications built on it.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).
