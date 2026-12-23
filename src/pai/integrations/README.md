# Integrations

Outside services a user connects to their account over the Model Context Protocol (MCP). Design:
`design_docs/02_plugin_system/integrations_mcp.md` (PAI-PLG-019). **In progress:** the catalogue and the storage exist; nothing calls a
service yet.

| Part | Does |
|---|---|
| `connectors/<id>.yaml` (repository root) | One reviewed file per service: address, sign-in, allowed tools, what each does, and every text the model sees |
| `catalog.py` | Reads and checks those files. A broken one stops the start |
| `pai/storage/repositories/integration.py` | Connections, their tools and their encrypted tokens, always per user |
| `pai/security/encryption.py` | One key per purpose from `SECURITY__ENCRYPTION_KEY` |

**Adding a service.** Write `connectors/<id>.yaml`. Give each tool an `effect` (`read`, `write`, `outward`, `destructive`), a description of at
least 60 characters and the parameters to offer, in your own words. List a parameter that names a recipient under `literal`. Take names
from the server's real tool list. A tool or parameter that is not in the file is never offered.

Tests: `.venv/bin/python -m pytest tests/integrations -q`.
