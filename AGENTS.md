# Repository conventions

- z2mify is access only. See the scope in `README.md`.
- Only `z2mify/client.py` talks to a transport.
- Model devices by capability, never by vendor or model. New hardware must work
  without code changes when it exposes known features.
- Public models are frozen Pydantic v2 models that `model_dump()` to JSON.
- Log and skip malformed Zigbee2MQTT payloads, never raise them into consumer
  code.
- Put the reason for a special case or protocol detail in a name or a test name,
  not in a comment.
- Document consumer behaviour in `README.md` and user-visible changes in
  `CHANGELOG.md` under `Unreleased`.

Run `uv run smelt check --changed` while editing. Before finishing, run:

```bash
uv run prek run --all-files
uv run pytest
```

Give every `noqa`, `ty: ignore` and `smelt: ignore[family/rule-name]` a reason
after ` -- `. mypy rejects that form: write `# type: ignore[code]  # reason`.
Do not relax `smelt.yml` or record debt to pass a check.
