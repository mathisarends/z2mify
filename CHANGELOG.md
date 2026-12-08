# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `Z2M`, an async client that loads devices, groups and capabilities from
  Zigbee2MQTT's retained `bridge/devices` and `bridge/groups`, waits until the
  registry is ready and reconnects with exponential backoff.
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
- `z2mify.testing.FakeZ2M`, an in-memory Zigbee2MQTT for consumer tests.
- `z2mify devices`, a debug listing.
