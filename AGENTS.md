# Repository conventions

Run `uv run smelt check --changed` while editing and `uv run smelt verify` after
changing code or the policy.

- z2mify is access only: discovery, state, events and commands for
  Zigbee2MQTT. Presence logic, automations, persistence and CLIs for end users
  belong in the consumers (circadia, climago, omarchy-zigbee). See the
  non-goals in `README.md` before widening the scope.
- Only `z2mify/client.py` talks to a transport. Everything else works on decoded
  payloads without MQTT; `z2mify.testing` replaces the transport for tests.
- Model devices by capability, never by vendor or model. New hardware must work
  without code changes when it exposes known features.
- Public models are frozen Pydantic v2 models that `model_dump()` to JSON.
  Client options such as `Timing` are frozen dataclasses.
- Raise a `Z2MError` subclass that names the failure. `TypeError` stays for
  arguments of the wrong kind.
- Malformed payloads from Zigbee2MQTT are logged and skipped, never raised into
  consumer code.
- Put the reason for a special case or a Zigbee2MQTT protocol detail in a name or
  in a test named after it, not in a comment, and document behaviour for
  consumers in `README.md`.
- Document user-visible changes in `CHANGELOG.md` under `Unreleased`.

Before finishing a change, run:

```bash
uv run prek run --all-files
uv run pytest
```

Give every `noqa`, `ty: ignore` and `smelt: ignore[family/rule-name]` a reason
after ` -- `. mypy rejects that form, so write `# type: ignore[code]  # reason`.
Do not relax `smelt.yml` or record debt to pass a check.
