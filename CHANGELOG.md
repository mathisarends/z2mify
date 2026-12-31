# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Development checks run on Smelt 0.42.0 and its Smelt Policy. The shared Smelt
  settings are checked in as `.smelt/base.yml`, and `smelt policy check --active`
  fails when the copy was edited or is outdated. Ruff is a direct development
  dependency, and the project maintains its rules in `.smelt/ruff.toml`. Smelt
  also reports nested classes, local helpers that use no enclosing state,
  branches with more than 10 statements, Markdown files that `docs.allow` does
  not list and READMEs with more than 400 words of prose.

## [0.10.0] - 2026-12-22

### Breaking

- `Z2M()` takes its timeouts and reconnect delays as one `Timing` and the login as
  `Credentials`. The old keyword arguments raise `TypeError`. Names, units and
  defaults of the values stay the same, and `FakeZ2M.client()` is unchanged.

  ```python
  # before
  Z2M(
      "mqtt://homeserver",
      username="z2mify",
      password=password,
      ready_timeout_seconds=None,
      command_timeout_seconds=10,
      sync_timeout_seconds=5,
      min_reconnect_delay_seconds=1,
      max_reconnect_delay_seconds=60,
  )

  # after
  from z2mify import Credentials, Timing

  Z2M(
      "mqtt://homeserver",
      credentials=Credentials(username="z2mify", password=password),
      timing=Timing(
          ready_timeout_seconds=None,
          command_timeout_seconds=10,
          sync_timeout_seconds=5,
          min_reconnect_delay_seconds=1,
          max_reconnect_delay_seconds=60,
      ),
  )
  ```

  `Credentials` still overrides the username or password in the URL, each on its
  own.

- Invalid input raises a `Z2MError` that names the failure. `except ValueError`
  keeps working, because each class is also a `ValueError`, but an
  `except Z2MError` placed before it now catches these errors:

  | Before | After | Raised for |
  | --- | --- | --- |
  | `ValueError` | `InvalidCommand` | a value the device doesn't accept, or a `confirm=True` it can't confirm |
  | `ValueError` | `InvalidEventFilter` | `feature=` together with events that have no property |
  | `ValueError` | `InvalidBrokerUrl` | a broker URL without a host, with an unknown scheme or an invalid port |

- `StateReported.payload`, `Action.payload` and `DeviceState.raw`, `values` and
  `updated_at` are read-only mappings instead of dicts. All handlers and streams
  receive the same event, so a handler that changed one of them also changed the
  report for the others. Now `event.payload["x"] = 1` raises `TypeError`.
  - Reading, comparing with a dict, `match` patterns such as `{"action": str()}`,
    `model_dump()` and the JSON schema stay the same.
  - Call `dict(event.payload)` where you need a real dict: for `json.dumps()`,
    `isinstance(..., dict)`, `copy.deepcopy()`, `pickle` or your own changes.
  - Nested JSON objects such as `payload["color"]` are still plain dicts shared
    by all handlers. Copy them before you change them.
- `LightState.color` is a read-only mapping instead of a dict, for the same
  reason: the `old` and `new` light states of a `ValueChanged` are shared by all
  handlers. Now `event.new.color["x"] = 0.5` raises `TypeError`. Reading,
  comparing, `model_dump()` and the JSON schema stay the same. Call
  `dict(state.color)` where you need a real dict.

### Changed

- Development checks run on Smelt 0.33.0 and its house policy. The project
  policy keeps only what differs from that base, and the README, contributing
  guide and vision now have word budgets with at most 60 words per paragraph.
  Module names keep at most two name parts, and sibling modules imported
  together must not share a filename prefix. Mutable collections in frozen
  models, duplicated enums or parameter types, exclusive boolean flags and union
  discriminators not named `type` fail the check. So do tests that import another
  test module and methods that name their own class instead of `Self` as the
  return type.

## [0.9.0] - 2026-12-20

### Added

- Python 3.15 support. On Python 3.15 and later, z2mify requires Pydantic 2.14
  or newer within the 2.x series.
- `AnyReading` is the type of the values in `DeviceState.values`: a JSON value or
  one of the state models such as `LightState`.
- `z2mify.testing.switch()` accepts `access=`, e.g. `switch(access=1)` for a
  read-only switch.
- `FakeZ2M.add_device(exposes=None)` publishes a device without a definition, like
  one that is still joining.

### Changed

- **Breaking:** Options that hold a duration name their unit, and the reconnect
  delays are two options instead of a pair. `Z2M()` and `FakeZ2M.client()` raise
  `TypeError` for the old names. The defaults stay the same.
  - `ready_timeout` is `ready_timeout_seconds`, also as an attribute of `Z2M`.
  - `command_timeout` is `command_timeout_seconds`, also as an attribute of `Z2M`.
  - `sync_timeout` is `sync_timeout_seconds`.
  - `reconnect_backoff=(1.0, 30.0)` is `min_reconnect_delay_seconds=1.0` and
    `max_reconnect_delay_seconds=30.0`.
- **Breaking:** `FakeZ2M.client()`, `add_device()` and `update_device()` declare
  their keyword arguments. Editors complete them, and a misspelled device field
  raises `TypeError` instead of ending up in `bridge/devices`.
  - `definition=` is gone. Pass `exposes`, `model` and `vendor` to `add_device()`,
    or complete recorded entries to `FakeZ2M(devices=...)`. Replace
    `definition=None` with `exposes=None`.
  - `update_device()` leaves the fields you omit or set to `None` unchanged.
- Type checkers now see the types of data that was `Any` before. Runtime
  behaviour and serialized output stay the same.
  - `DeviceState.values` is `dict[str, AnyReading]`. Narrow a value before you
    calculate with it, or read it with `device.get(Temperature).value`.
    Its JSON schema names the state models.
  - `FakeZ2M.state()`, `RecordedCommand.payload` and the expose builders return
    JSON objects. `FakeZ2M` also accepts read-only mappings as input.
- Development checks use Smelt 0.29.0. They cover untyped dictionaries,
  hidden keyword arguments, unpacked generators, real-time waits in tests,
  parallel mappings, repeated string dispatch, complex boolean conditions and
  durations without a unit. In tests they also cover unbounded polling loops,
  bundled exception cases, unnamed or redundant parametrized cases and
  assertions that hide the compared values.

### Fixed

- The registry keeps the same device instance when a malformed entry is
  followed by the last valid definition. Live readings stay attached.

## [0.8.0] - 2026-12-18

### Added

- `DeviceUpdated` joins `AnyEvent` when the metadata, exposes or capabilities of
  a known device change, e.g. when a joining device finishes its interview.
  Update exhaustive matches to handle the new event.
- `MessageSkipped` joins `AnyEvent` for malformed messages and malformed devices,
  groups and exposes in `bridge/devices` and `bridge/groups`, with the topic and
  the error. `Decoder.feed()` returns it as well. The log lines stay.
- `feature=` can be combined with `ValueChanged`, capability classes and `Action`,
  e.g. `events(ValueChanged, feature="formaldehyd")` for the changes of one
  property without a typed capability.
- `Z2M(ready_timeout=None)` retries an unreachable broker on the first connection
  and waits for the device registry as long as it takes.
- `FakeZ2M.update_device()` changes the exposes and other registry fields of a
  device.
- `Light.brightness_range`, `color_temp_range` and `kelvin_range` are
  `ValueRange` tuples with `low` and `high`, and the entries of
  `FakeZ2M.commands` have `name`, `command` and `payload`. Both still unpack and
  compare like plain tuples.

### Changed

- Development checks use Smelt 0.26.0 and its v4 policy. Smelt checks direct
  MQTT imports and access to the capabilities facade, including supported
  dynamic imports for module boundaries. It also reports unused definitions,
  unnamed tuple records and tests that only check their own stubs. Ruff's
  `BLE001` replaces the removed Smelt rule for broad exception handlers.
- Only interfaces such as `Transport` and `Session` keep docstrings, so `help()`
  and editors no longer show descriptions for the other classes and functions.
  The README documents their behaviour.

### Fixed

- A malformed expose no longer drops its whole device. It is logged and left
  out, including inside lights and other nested exposes.
- A known device stays when its entry in `bridge/devices` is malformed, instead
  of being reported as removed.
- `device.set()` and `group.set()` with `confirm=True` no longer time out when the
  payload has options that are never reported, such as `transition`. A payload of
  write-only properties raises `ValueError` before it is sent.
- `cover.stop(confirm=True)` waits for the next `state` report instead of for
  `STOP`, which Zigbee2MQTT's standard covers never report. `FakeZ2M` no longer
  reports `STOP` as a state.
- A broker account without access to `z2mify/sync/<client_id>` no longer
  reconnects in a loop after the first lost connection. z2mify logs a warning
  and emits `Resynced` after `sync_timeout`.
- `BrokerAddress` hides its password in `repr()`, and errors about a broker URL no
  longer quote it.
- `Decoder.feed()` returns `ValueChanged` only for values that changed, like
  `Z2M` already did.

### Removed

- `include_unchanged` on `events()` and `on()`, deprecated since 0.3.0. Subscribe
  to `StateReported`, which is emitted for every state message.

## [0.7.0] - 2026-12-12

### Added

- `Device.exposes`, `features`, `feature(key)`, `has_feature(key)` and
  `devices.with_feature(key)` for advertised MQTT properties. Live `Feature`
  handles support validated writes, targeted refreshes and metadata inspection.
- `feature=` on streams and callbacks selects reports containing a payload key.
- `Climate` and `ClimateState` support thermostat endpoints, heating and cooling
  setpoints, modes, presets, fan modes and running state. Individual climate
  properties continue to emit `RawFeature` changes.
- `Action` joins `AnyEvent` for live button, remote and dial reports, including
  repeats. Update exhaustive matches to handle the new event. Retained
  replays do not emit actions. `FakeZ2M` excludes transient action fields
  from subsequent cached reports.
- Typed air and soil measurements (`CO2`, `VOC`, `VOCIndex`, `PM25`, `PM10`,
  `SoilMoisture`) and binary indicators (`WaterLeak`, `Smoke`, `CarbonMonoxide`,
  `Gas`, `BatteryLow`, `Tamper`). For these properties, replace `RawFeature`
  change filters with the new classes. The generic property API is unchanged.
- `Cover`, `Fan` and `Lock` provide typed endpoint controls and state snapshots
  alongside individual `RawFeature` changes. Commands use the advertised keys,
  binary encodings, ranges and mode choices.

### Fixed

- Device refreshes now request composite properties only at their outer key.
  Numeric writes check declared steps and reject non-finite numbers. Binary
  writes and binary control readings distinguish booleans from numeric values.
- Groups keep default light and switch controls when an endpoint advertises
  unrelated capabilities. Endpoint-specific controls still take precedence.
- Command confirmations accept the declared value of a numeric preset as well
  as its name and distinguish booleans from numeric 0 and 1.
- `FakeZ2M` drops custom action properties from its cache after each report
  so unrelated updates do not repeat a gesture.

## [0.6.0] - 2026-12-12

### Added

- `StateReported.value_updated_at()` exposes the last report time of a
  sensor in the event snapshot. `FakeZ2M(cache_state=False)` supports
  partial reports without repeating cached readings.

### Fixed

- Reconnects retry automatically when the retained replay marker times out.
- Binary sensors distinguish booleans from numeric 0 and 1 while respecting
  numeric values explicitly declared by the device.

## [0.5.0] - 2026-12-12

### Added

- `StateReported.reading(kind, endpoint)` decodes a binary or numeric sensor
  from a single message, including repeated values. `contains(kind, endpoint)`
  distinguishes a missing key from an invalid reading.
- `await z2m.sync()` waits for messages before a broker echo to reach
  synchronous handlers on the current session. `sync_timeout` defaults to
  five seconds and limits the wait before `SyncTimeout`.

### Fixed

- Retained or stale messages on the sync topic can no longer end startup
  replay early or trigger `Resynced` after a reconnect.

## [0.4.0] - 2026-12-09

### Added

- `z2mify.transport` is documented as public API: `Transport`, `Session`,
  `Message`, `BrokerAddress` and `MqttTransport` for `Z2M(transport=...)`.
- `Resynced`, emitted after `ConnectionRestored` once the broker has replayed
  the retained messages, so devices, state and `bridge_online` are current
  again.

### Changed

- `ConnectionLost.reason`, the message of the error that ended the session,
  so applications can record it without hooking into `logging`. The field
  is required, so a `ConnectionLost` built by hand or serialized by an earlier
  version needs one.

### Fixed

- `bridge_online` is `None` while the broker is unreachable and after
  `close()`. The retained `bridge/state` after a reconnect emits
  `BridgeStateChanged` again, even when it repeats the state from before.

## [0.3.0] - 2026-12-08

### Added

- `Decoder`, the synchronous, I/O-free core of `Z2M`. `feed(topic, payload,
  at=...)` applies one Zigbee2MQTT message and returns its events, stamped with
  the given time, so recorded traffic replays deterministically.
- `Z2M(clock=...)` stamps events and state updates with an injected clock.
- `ValueChanged.retained` and `AvailabilityChanged.retained` tell values the
  broker replayed from a retained message, for example on reconnect, from live
  reports.
- `StateReported`, one event per state message before its `ValueChanged`
  events, with the `payload`, the names of the `changed` capabilities,
  `retained` and a typed `value(kind, endpoint)` lookup. Unfiltered streams and
  handlers receive it as well.

- `BridgeStateChanged` and `Z2M.bridge_online` report whether Zigbee2MQTT
  itself is running, from its retained `bridge/state`, also while the broker
  stays up. `FakeZ2M` reports itself online and offers `set_bridge_state()`.

- `Presence`, `device.presence`: the binary `presence` of mmWave radar
  sensors, separate from the `Occupancy` of PIR motion sensors. Replace
  `RawFeature` filters for `presence` with `Presence` in `events()` and `on()`.

### Deprecated

- `include_unchanged` on `events()` and `on()`. Subscribe to `StateReported`,
  which is emitted for every state message.

### Fixed

- `device_state` on device events is the state right after the event. It used
  to read the current state, so an event taken from a stream later showed the
  values of newer reports.
- Device events use that same snapshot when serializing device and capability
  fields, so JSON round-trips preserve the recorded values and timestamps.
- State and availability messages received before discovery replay in arrival
  order with their original payloads, timestamps and retained flags. A live
  message can no longer make an earlier retained reading appear live.

## [0.2.0] - 2026-12-08

### Changed

- `Device.type` is a `DeviceType` StrEnum. Unrecognized Zigbee2MQTT roles
  read as `DeviceType.UNKNOWN`. `Light.color_modes` holds `ColorMode`
  members. Both enums compare equal to the strings they replace.
- `access` on exposes and capabilities is an `Access` flag instead of an
  `int`, and `RawFeature.expose_type` is an `ExposeType` for known types.
- `FakeZ2M.set_availability()` requires `online` as a keyword argument,
  for example `await fake.set_availability(name, online=True)`.

### Fixed

- `DeviceState.values` prefers typed capabilities over raw features of the
  same name. When both `illuminance` and `illuminance_lux` are exposed,
  `values["illuminance"]` holds the lux reading.
- IEEE addresses match case-insensitively in `events(device=...)`,
  `on(device=...)`, `in z2m.devices` and `rooms=` mappings.
- A confirmed raw `set()` with a lower-case `toggle`, or with a toggle value
  an expose declares, completes on a fresh report of the toggled property.

## [0.1.0] - 2026-12-08

### Changed

- Exposes are a discriminated union on the `ExposeType` StrEnum
  (`NumericExpose`, `BinaryExpose`, `EnumExpose`, `TextExpose`,
  `CompositeExpose`, `ListExpose`, `LightExpose`, `SwitchExpose`,
  `SpecificExpose`, `UnknownExpose`) instead of one `Expose` model with every
  field. Parse raw lists with `parse_exposes()`.
- Capabilities carry a `type` from the `CapabilityType` StrEnum instead of the
  `attribute` class variable; `AnyCapability` is their discriminated union.
  `RawFeature.type` is now `RawFeature.expose_type`.
- Events carry a `type` from the `EventType` StrEnum. Streams and handlers
  receive `AnyEvent`, a discriminated union, so `match` narrows each case and
  events round-trip through JSON. Events support positional
  match patterns, e.g. `case ValueChanged(device, Temperature(), old, new)`.
- Serialized device events include a state snapshot. Decoding the event
  restores device and capability values and timestamps, including typed
  `LightState` and `PowerReading` values in `ValueChanged` events.
- Numeric writes with a preset name are checked against the declared presets.

### Added

- `Z2M`, an async client that loads devices, groups and capabilities from
  Zigbee2MQTT's retained `bridge/devices` and `bridge/groups`, waits until the
  registry is ready and reconnects with exponential backoff.
- Cancelling startup closes the MQTT session and the same client can connect
  again. Malformed registry entries and non-finite state reports are skipped so
  valid entries and subsequent updates remain usable.
- Capabilities typed by expose: `Temperature`, `Humidity`, `Pressure`,
  `Occupancy`, `Illuminance`, `Contact`, `Battery`, `LinkQuality`, `Switch`,
  `Light` and `PowerMeter`, plus `RawFeature` for everything else.
- A synchronous state cache with availability, `last_seen` and per-value
  `updated_at`.
- `events()` streams and `on()` callbacks for value, availability, registry and
  connection changes, with capability, device, room, group and event filters.
- Validated commands for switches, lights and groups in friendly units, a raw
  `Device.set()` escape hatch and `confirm=True`.
- Rooms from the friendly-name convention, a mapping or a resolver.
- Capability searches include devices with multiple matching endpoints, and
  group controls use the endpoint assigned to each member.
- `z2mify.testing.FakeZ2M`, an in-memory Zigbee2MQTT for consumer tests.
- `z2mify devices`, a debug listing.

### Fixed

- Commands through removed device or group handles are rejected, even if a
  different entity reuses the same MQTT name.
- Confirmed commands require fresh reports of the expected properties,
  including the requested light color.

[Unreleased]: https://github.com/mathisarends/z2mify/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/mathisarends/z2mify/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/mathisarends/z2mify/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/mathisarends/z2mify/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/mathisarends/z2mify/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/mathisarends/z2mify/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mathisarends/z2mify/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/mathisarends/z2mify/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/mathisarends/z2mify/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/mathisarends/z2mify/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/mathisarends/z2mify/releases/tag/v0.1.0
