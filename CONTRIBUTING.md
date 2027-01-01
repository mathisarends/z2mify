# Contributing to z2mify

z2mify is intentionally small: typed, async access to Zigbee2MQTT devices,
their state, their events and their commands. A small API surface, clear types
and predictable behaviour matter more than a long feature list.

## Scope

A change is in scope when it helps a consumer answer one of four questions:
which devices exist, what state they are in, what is happening right now, and
what can be controlled. Presence logic, automations, schedules, persistence and
end-user CLIs belong in the consuming application.

## Development setup

```bash
uv sync
uv run prek install
```

## Checks

The commit hook and CI run the same checks from `uv.lock`:

```bash
uv run prek run --all-files
uv run pytest
```

`prek` runs Ruff (lint and format), mypy and ty (types), Pylint (control flow
and overrides) and Smelt (conventions and import cycles). `pyproject.toml` and
`smelt.yml` configure them. `uv run smelt style sync` writes
`.smelt/style.yml`; never edit it. `.smelt/ruff.toml` holds the Ruff rules.

Before adding or moving a module, ask Smelt which layer and rules apply:

```bash
uv run smelt context z2mify/<module>.py --guide
```

Dependencies point downwards: `errors`, then `exposes` and `live`, then the
models (`capabilities`, `device`, `events`, `rooms`), then `bridge` and
`registry`, `decoder` and `client`. Only `transport` imports aiomqtt. Change
`smelt.yml` deliberately when the architecture changes, not to silence a finding.

Unit tests run offline. They use recorded, anonymised `bridge/devices` payloads
in `tests/fixtures/` and the in-memory `z2mify.testing.FakeZ2M` broker.

Unit tests mirror the package: `tests/capabilities/test_controls.py` covers
`z2mify/capabilities/controls.py`, and `test_<module>_<topic>.py` adds a topic.

Integration tests talk to a real Mosquitto broker and are skipped by default:

```bash
docker run --rm -p 1883:1883 eclipse-mosquitto:2 mosquitto -c /mosquitto-no-auth.conf
Z2MIFY_TEST_BROKER=mqtt://localhost:1883 uv run pytest -m integration
```

## CI and releases

Pull requests and pushes to `main` run the hooks, unit tests on Python 3.12
through 3.15, the Mosquitto integration tests, and a package build. CI checks the
wheel and source distribution metadata and installs the wheel on Python 3.12.

A pushed `v<version>` tag must point to a commit on `main` and match the
version in `pyproject.toml`. The release workflow runs the same CI checks,
then publishes the checked distributions to PyPI and attaches them to the
GitHub release.

## Adding a capability

1. Add a fixture device that exposes the feature to `tests/fixtures/`.
2. Add its `CapabilityType` to `z2mify/capabilities/capability.py` and the class to
   the module of its kind: `sensors`, `switches`, `lights` or `controls`.
3. Map its expose in `z2mify/capabilities/mapping.py` and add it to
   `AnyCapability` there.
4. Add a typed accessor on `Device` and export the class from
   `z2mify.capabilities` and `z2mify`.
5. Cover parsing, state and (for writable capabilities) command validation.
6. Note the addition in `CHANGELOG.md` under `Unreleased`.
