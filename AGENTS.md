# Repository conventions

Use `uv run smelt context <path> --guide` for the rules that apply to a module.
Run `uv run smelt check --strict-coverage --fail-on warning` after changing code or the policy.

- z2mify is access only: discovery, state, events and commands for
  Zigbee2MQTT. Presence logic, automations, persistence and CLIs for end users
  belong in the consumers (circadia, climago, omarchy-zigbee). See the
  non-goals in `README.md` before widening the scope.
- `z2mify/client.py` is the only module that talks to a transport, and
  `z2mify/transport.py` the only one that imports aiomqtt. Everything else
  works on decoded payloads so it can be tested without MQTT. The layers in
  `smelt.yml` enforce this; `z2mify.testing` replaces the transport for tests.
- Model devices by capability, never by vendor or model. New hardware must work
  without code changes when it exposes known features.
- Name modules and packages without a leading underscore. Python special
  modules such as `__init__.py` and `__main__.py` keep their standard names.
- Use absolute imports everywhere, also for re-exports in `__init__.py`.
- Declare `__all__` only in `__init__.py`.
- Public models are frozen Pydantic v2 models that `model_dump()` to JSON.
  Client options such as `Timing` are frozen dataclasses.
- Raise a `Z2MError` subclass that names the failure. `TypeError` stays for
  arguments of the wrong kind.
- Malformed payloads from Zigbee2MQTT are logged and skipped, never raised into
  consumer code.
- Write no comments and no module docstrings. Only Protocols and abstract
  classes have docstrings. Put the reason for a special case or a Zigbee2MQTT
  protocol detail in a name or in a test named after it, and document behaviour
  for consumers in `README.md`.
- Document user-visible changes in `CHANGELOG.md` under `Unreleased`.

Before finishing a change, run:

```bash
uv run prek run --all-files
uv run pytest
```

`prek` runs Ruff, mypy, ty, Pylint and Smelt from `uv.lock`. Give every `noqa`
and `ty: ignore` a reason after ` -- `. mypy rejects that form, so write
`# type: ignore[code]  # reason`. Use `# smelt: ignore[family/rule-name] -- reason`
for an inline Smelt exception. Do not relax `smelt.yml` or record debt to pass a
check.
