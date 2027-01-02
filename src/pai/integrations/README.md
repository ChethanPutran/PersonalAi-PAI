# Integrations

Outside services a user connects to their account over the Model Context Protocol (MCP). Design:
`design_docs/02_plugin_system/integrations_mcp.md` (PAI-PLG-019). **In progress:** the tools of a connected service work in chat, for agents and in schedules; a service is
connected in the app (Capabilities, Integrations) or on the web Settings page. Off by default: `integrations.enabled` (config.yaml, read at startup).

| Part | Does |
|---|---|
| `connectors/<id>.yaml` (repository root) | One reviewed file per service: address, sign-in, allowed tools, what each does, and every text the model sees |
| `catalog.py` | Reads and checks those files. A broken one stops the start |
| `client.py` `ServiceClient` | One call to one server: time limit, result cut at `max_result_bytes`, every failure mapped to a `CallProblem` and a `FailureClass`; hands a service's own yes-or-no question to `ask` |
| `pages.py` `with_extent` | Whether an answer is only the first page: a token or address of the next page, a flag, or a larger total becomes `truncated` (and `total`) |
| `tools.py` | Lays the file's rules over the server's schema: types from the server, texts from the file |
| `service.py` `IntegrationService` | Connect (tries the token first), new token, disconnect, switch a tool, call; leaves a failing service alone for two minutes |
| `oauth.py` `BrowserSignIn` | Signing in at a service in the browser: the link, the page that names the PAI account, the way back. The protocol is the MCP library's |
| `pai/storage/repositories/oauth_store.py` | Where the library keeps tokens and half-finished sign-ins, encrypted, in the main database |
| `pai/api/routes/integrations_sign_in.py` | `POST /integrations/{id}/sign-in` and the two public pages; needs `integrations.public_base_url` |
| `capabilities.py` | A service's tools as PAI sees them: `EFFECT_POLICIES` (effect -> risk, asks, how long an approval lasts), the manifest for authorization, the entry for the planner |
| `custom.py` | Servers a user adds by address: the connector file made from the server's own list, and the network that only reaches public addresses |
| `servers/` | PAI's own MCP servers (`youtube.py`; `outlook.py`, `onedrive.py` and `teams.py` on `graph.py`) and `LocalServers`, which runs them in this process under an address that exists nowhere else |
| `file_text.py` | The text of a Word, Excel, PDF or text file from a service, read by the code for uploads |
| `wiring.py` | The one place that connects the feature to the router, authorization, risk levels, planning and executors at startup |
| `pai/api/routes/integrations.py` | `/integrations`: list, connect, new token, switch a tool, disconnect. Owner only |
| `pai/api/user/integrations-settings.js`, `frontend/lib/{integrations,ui/integrations}/` | The web section and the app screens |
| `pai/executors/mcp.py` `McpExecutor` | Runs a task through `IntegrationService.call`; a service's question goes to `TaskManager.ask_while_running`, except for a schedule or a once-per-item step |
| `pai/storage/repositories/integration.py` | Connections, their tools and their encrypted tokens, always per user |
| `pai/security/encryption.py` | One key per purpose from `SECURITY__ENCRYPTION_KEY` |

**Outlook, OneDrive and Teams** need one at Microsoft (`docs/installation/microsoft-services.md`), for personal and work accounts together.

**Google** needs an app the owner registers: `docs/installation/google-services.md`. A connector file with `client: google` is offered only when its keys are in `.env`; what is special
about such a company is in `oauth.COMPANIES`.

**Adding a service.** Write `connectors/<id>.yaml`. A tool's key is PAI's name for it (`a-z0-9_`); put
the server's in `on_server` when it differs. Give each tool an `effect` (`read`, `write`, `outward`, `destructive`), a description of at
least 60 characters and the parameters to offer, in your own words. List a parameter that names a recipient under `literal`. If a changing tool takes ids, name under `subject` the reading tools
that say what they stand for: the approval shows it. `daily_limit` gives each user so many calls a day where all share one allowance. Take names
from the server's real tool list; for a service with a sign-in page record it (Google gives its list without one) with `scripts/record_connector_tools.py <url> <file>`. A tool or parameter that is not in the file is never offered.

`tests/integrations/fake_service.py` is a real MCP server inside the test with switches for its faults; no test uses the network. `fake_sign_in.py` puts a real
sign-in server in front of it.

Tests: `.venv/bin/python -m pytest tests/integrations -q`.
