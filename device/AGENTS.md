# device/ — the `pai-device` agent (import name `pai_device`)

Adds to the root `AGENTS.md`; this file wins where it is more specific.

- **Imports nothing from `pai`.** The device speaks only the backend's public HTTP/WebSocket API, so it can be installed
  alone (`pip install ./device`). A shared shape is duplicated as a small Pydantic model here and covered by a contract
  test, never imported from the backend.
- Frames and messages exchanged with the backend are Pydantic models with enum `type` values (same wire strings as the
  backend's). No ad-hoc dicts for WS frames.
- Everything that touches the host (files, processes, ptys, plugin install) re-checks its own rules locally (folder rules,
  remote-access switches); never trust a frame because it came from the backend. Fail closed until the switches arrive.
- Plugin installs run only commands the manifest allows (`postInstall` starts with `python`); no shell strings, always an
  argument list.
- `print()` is allowed only in the command-line modules (`cli*.py`, `voicecli.py`, `pai_update`); everything else logs.
  Logs and crash reports are redacted (paths, tokens, passwords, e-mails).
- Tests: `.venv/bin/python -m pytest device/tests -q` (must pass with the device package alone).
- Lint ratchet applies to `device/src` and `device/tests` like the backend.
