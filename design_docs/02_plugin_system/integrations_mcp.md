# Integrations over MCP (Google, GitHub, YouTube, Microsoft and custom servers)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-019 |
| Title | Integrations: outside accounts connected through the Model Context Protocol |
| Module | [02 Plugin System](README.md) |
| Status | Approved |
| Implementation status | Phase 0 done 2026-12-23 (`uvicorn` upgraded, spike answers in 4.2). Phase 1 in progress: the tools of a connected service work from chat, agents, schedules and `foreach`, and is connected in the app or on the web Settings page. Left in phase 1: a check with a real GitHub token. Phase 2 in progress: signing in at a service in the browser is built (backend, app, web) and the user is told when a sign-in has ended; Notion, Canva and Hugging Face with an account have connector files written from their recorded tool lists. A reply to a request that names a service that is not connected has a Connect button. Left: a check with real accounts Phase 3 built: Google Calendar, Gmail and Drive with the owner's own client at Google; left: a real sign-in. Phase 4 built, never tried with a real account: the search rule, the complete approval, questions of a service, and sending, sharing and deleting at Google. Phase 5: YouTube and servers a user adds by address |
| Created / Updated | 2026-12-22 / 2026-12-23 |
| Version | 1.12 |
| Related | [skills.md](../01_orchestration/skills.md) (PAI-ORCH-023: skills use these tools), [routines_handoff_integrations_plan.md](../11_agents_and_automation/routines_handoff_integrations_plan.md) (PAI-AGT-006 Part C, replaced by this document), [capability_routing.md](../01_orchestration/capability_routing.md), [task_references_design.md](../01_orchestration/dag_planner/task_references_design.md) (taint), [two_factor.md](../08_security/two_factor.md) (encryption at rest) |
| Implementation references | `src/pai/integrations/` (`wiring.py` connects it to the rest), `src/pai/storage/repositories/oauth_store.py`, `src/pai/executors/mcp.py`, `src/pai/api/routes/integrations.py`, `src/pai/api/routes/integrations_sign_in.py`, `src/pai/api/user/connect.html`, `docs/installation/google-services.md`, `scripts/record_connector_tools.py`, `src/pai/api/user/integrations-settings.js`, `frontend/lib/integrations/`, `frontend/lib/ui/integrations/`, `src/pai/integrations/servers/`, `connectors/` |

## 2. Problem Statement

PAI acts on the user's devices and on data it holds itself. It cannot read the user's mail, calendar, cloud files or
repositories. The owner wants Google Calendar, Gmail, Drive, GitHub and YouTube first, then Microsoft (Outlook, Teams, OneDrive)
and others (Hugging Face, Notion, Canva), all over one protocol: MCP. PAI becomes an MCP **host** (client). Exposing PAI itself as an MCP server is a
different feature and not covered.

## 3. Goals and Non-Goals

### Goals
- Connect an account in a few clicks (app or web) and use it in chat, schedules, agents and skills.
- One path for every service: an MCP tool becomes a PAI capability and passes the same planner checks, authorization,
  confirmation, taint, audit and tracing as every other capability.
- PAI decides what a tool may do. Nothing an MCP server says can lower a risk or skip an approval.
- Tokens are per user, encrypted, never shown, logged, traced or given to a model.
- Adding another official server is a reviewed data file, not new code.

### Non-Goals
- MCP servers as local programs (stdio) inside the backend: that is running other people's code next to the database.
- MCP resources, prompts, sampling and roots. Only tools (sampling and roots are deprecated in the 2026-07-28 spec).
- A marketplace or automatic discovery of servers.

## 4. What the services really offer (checked 2026-12-22)

| Service | Official MCP server | How PAI connects | Consequence |
|---|---|---|---|
| Gmail | Yes, generally available: `https://gmailmcp.googleapis.com/mcp/v1` | OAuth with the owner's own Google Cloud client | Phase 3 |
| Google Calendar | Yes: `https://calendarmcp.googleapis.com/mcp/v1` | same client | Phase 3 |
| Google Drive | Yes: `https://drivemcp.googleapis.com/mcp/v1` | same client | Phase 3 |
| GitHub | Yes: `https://api.githubcopilot.com/mcp/`, read-only form `/readonly`, `X-MCP-Toolsets` header | Personal access token, or an own GitHub App (no dynamic registration) | Phase 1: a token needs no callback URL |
| Hugging Face | Yes: `https://huggingface.co/mcp` | Answers without an account; OAuth for the user's own data | Phase 1 without sign-in, phase 2 with it |
| Notion | Yes: `https://mcp.notion.com/mcp` | OAuth, PAI registers itself | Phase 2 |
| Canva | Yes: `https://mcp.canva.com/mcp` | OAuth, PAI registers itself | Phase 2 |
| YouTube | **No** server in Google's lists | PAI's own small MCP server over the YouTube Data API v3 | Phase 5 |
| Spotify | **None found** | see 4.1 | **Dropped** (owner, 2026-12-23) |
| Outlook mail and calendar, OneDrive | Only Work IQ, for organisations (below) | PAI's own MCP server over Microsoft Graph, one Entra app for personal and work accounts | Phase 6 |
| Teams (chats, channels) | same | same server; Graph supports it for **work or school accounts only** | Phase 6, hidden for a personal account |
| Work IQ (Microsoft 365) | Yes: `https://workiq.svc.cloud.microsoft/mcp` | Entra app, tenant admin consent, a Microsoft 365 Copilot licence per user and usage-based billing | Not used: Graph covers the same services without the licence |
| Microsoft Learn | Yes: `https://learn.microsoft.com/api/mcp`, no sign-in (checked 2026-12-23) | none | Phase 1 smoke test |

Notes that shape the design:
- **Self-registration.** The sign-in metadata of Hugging Face, Notion and Canva (read from the servers on 2026-12-23) offers a
  registration endpoint and client metadata documents, so the owner creates no app there. Google, GitHub, Slack, Asana and Box offer
  neither. That is why these three come before Google: they prove the OAuth flow without a cloud project. Not yet known: which
  callback addresses each of them accepts, and what their free plans allow. No account was connected and no tool was called.
- Google also serves `/mcp/v1self` for hosts without *elicitation* (the server asking the user something mid-call). Gmail
  `send_message` and Calendar `delete_event` are missing there, so phase 3 cannot send mail **by construction**.
- Google requires "Use this client for an AI-powered agent" on the OAuth client, and offline access for refresh tokens.
- YouTube allows 100 `search.list` calls a day **per Google project** (all PAI users share them), and captions can be
  downloaded only with permission to edit the video, so "summarise this video's transcript" is not possible officially.
- Microsoft Graph, from the permission tables of its reference (checked 2026-12-23): reading mail, events and files, uploading a
  file and sending mail work with personal and with work accounts; listing chats and posting to a chat or channel say "personal
  Microsoft account: not supported".
- A work tenant can require an administrator's consent for an outside app. Then the connect page says so and nothing is stored.

### 4.1 Spotify
Spotify's Developer Policy (effective 7 January 2027) lists under things "you must not build": "Do not create an agent or
assistant (including any AI agent or AI assistant)" or an app that controls Spotify by voice; III.14 also forbids ingesting
Spotify content into an AI model. PAI is an assistant with voice control. A community Spotify MCP server uses the same API
under the same policy and would hold the user's token. **Decision (owner, 2026-12-23): no Spotify connector.**

A device plugin over the operating system's media controls would work with any player and call no Spotify API. It is not planned;
it would be a separate feature with its own design doc.

### 4.2 Spike answers (phase 0, 2026-12-23)
Tried with `mcp` 2.4.1 in its own environment; no account was connected.

| Question | Answer | How it is known |
|---|---|---|
| Two processes refresh the same token | Safe: the SDK takes a lock in the shared store first. 6 rounds of 2 processes with 5 callers each made 1 refresh per round, and no refresh token was used twice | Run against a fake sign-in server that refuses a used refresh token |
| What our store must do | `get` and an atomic `compare_and_set`, never from a cache. Fernet text differs on every write, so the old value is decrypted and compared inside the transaction with the row locked | SDK source |
| Sign-in through `localhost` | Google accepts `http://localhost:<port>` and refuses any other bare IP address, so the SSH tunnel fits and `https://10.x.x.x` cannot | Google's validation rules. A real sign-in is still to be tried in phase 3 |
| Refresh tokens of a Google app in "Testing" | They end after 7 days. An app "In production" does not have that limit, and tokens issued earlier keep it | Google's OAuth documentation |
| Does GitHub's server need a Copilot plan | No, it is open to all GitHub users; only tools of paid features need the plan. An older GitHub blog post says otherwise, so phase 1 checks it with the owner's token | GitHub Docs |
| Hugging Face without sign-in | 3 read-only tools: `hub_repo_details`, `hf_fs` (search, list and read for models, datasets, Spaces, papers and docs, as small commands) and `hf_whoami` (not offered). A model search took 1.3 s | Recorded `tools/list` and one call |
| Microsoft Learn without sign-in | 3 read-only tools: `microsoft_docs_search`, `microsoft_docs_fetch`, `microsoft_code_sample_search`. One search returned 19,000 characters | Recorded `tools/list` and one call |
| What the SDK adds to our lock file | `mcp`, `mcp-types`, `sse-starlette`, `python-multipart`, `pywin32` (Windows only); no other version changes | `uv lock` on a copy |

What follows from it:
- `auth: {kind: none}` is a third kind of connector. The user still switches it on.
- `hf_fs` takes commands, so its connector description must teach the few forms PAI uses (search, list, read a card).
- Still open for phase 3: one Google consent or three, and what Google asks of an unverified app that reads Gmail.

### 4.3 What the phase 2 services publish (checked 2026-12-23, no account used)

| Service | Sign-in server | Registers PAI by itself | Says who answered (`iss`) | Tool list |
|---|---|---|---|---|
| Notion | `mcp.notion.com` | yes | yes | Names and texts in its docs (68 tools), parameters only partly |
| Canva | `mcp.canva.com` | yes | not stated; the callback address per sign-in server covers it | Not found in public documents |
| Hugging Face (`/mcp?login`) | `huggingface.co` | yes | not stated; as above | Not published |

None shows its real tools without a sign-in, and connector files are written from the real list only. So the owner signs in once per
service with `scripts/record_connector_tools.py`, which asks for the tool list and nothing else, keeps the sign-in in memory and gives it
back. The owner did so on
2026-12-23: 66, 41 and 6 tools. Canva accepts a `localhost` callback address.

## 5. Proposed Design

### 5.1 Overview

```
connectors/<id>.yaml (reviewed)      user connects an account (app / web)
          \                                 |
           v                                v
   IntegrationService  <---- OAuthApp (MCP SDK) + EncryptedOAuthStore (main DB)
      |  per user: connections + enabled tools
      v
   CapabilityRouter  --> planner, agents, skills see  gmail.search_threads, github.list_issues ...
      |
   SecurityManager.authorize (generated manifest, our risk, grants, admin policy, audit)
      |
   McpExecutor --> McpClient --> remote server (Streamable HTTP)
                            \--> integrations/servers (in process: YouTube, Microsoft)
```

| Component | Responsibility |
|---|---|
| `integrations/catalog.py` | Loads and validates `connectors/*.yaml` into `ConnectorSpec` at startup; an invalid file stops startup |
| `integrations/service.py` `IntegrationService(Manager)` | Connections, status, tool snapshots, enable/disable; invalidates the router cache |
| `integrations/oauth.py`, `store.py` | SDK `OAuthApp`; `OAuthStore` (atomic `compare_and_set`) on the main DB with Fernet |
| `integrations/client.py` | Opens a `Client`, lists and calls tools, timeouts, size caps, error mapping, SSRF guard |
| `integrations/capabilities.py` | Tool + connector rule -> capability entry and generated `PluginManifest` |
| `executors/mcp.py` `McpExecutor` | Third executor id `mcp_executor`; runs one authorized task |
| `src/pai/integrations/servers/` | PAI's own MCP servers (YouTube, Outlook, OneDrive, Teams); they import nothing else from `pai` |

**Library:** the official Python SDK, `mcp>=2.4,<3`. It speaks 2026-07-28 and falls back to the older handshake. Its
`OAuthApp` is made for this case: consent starts in one HTTP request and finishes in another, pending state lives in our
store, PKCE and issuer checks are done by the SDK. *Prerequisite, done
2026-12-23:* `uvicorn` 0.58.0 (the SDK needs 0.31.1 or later), with WebSocket, SSE and shutdown tests on the real server.

### 5.2 Why tools are per-user capabilities, not built-ins
`BuiltinCapabilityRegistry` is one global list; MCP tools differ per user and change at run time. The router therefore gets
a second source: `_build_index(user_id)` and `describe_capabilities_with_schema(user_id)` merge
`IntegrationService.entries(user_id)`, read from the database; connecting, disconnecting and switching a tool drop the cached index at once. Targets carry `executor_id="mcp_executor"`, `device_id="self"`,
`plugin_id=<connector id>`, `requires_device=False`.

Today only targets with `requires_device=True` go through `SecurityManager.authorize`; built-ins skip it and rely on the
global `confirming_builtins`. Integrations must **not** use that shortcut: both call sites (`TaskManager.run` and
`orchestrator.execute_action`) and the schedule check get one explicit rule, `needs_authorization` (`requires_device or executor_id ==
MCP_EXECUTOR`), so remembered grants, the admin "ask before each use" policy and audit apply to chat and agents alike. In
`authorize`, "enabled for this user" means `IntegrationService.offers`: an active connection with this tool on, asked again at
every call. The per-device remote-access check is skipped for a service only, and a service is refused on any device but `"self"`.

The manifest `authorize` needs is made from the connector file at startup (`capabilities.service_manifest`) and kept by
`PluginManager.register_service`, outside the plugin catalog: a service is not installed or switched on there. A test keeps
connector ids apart from every plugin and built-in family.

### 5.3 Names
- Catalog connectors: `<connector>.<tool>`: `gmail.search_threads`, `google_calendar.list_events`, `google_drive.read_file_content`,
  `github.*`, `youtube.*`. The part before the dot is the family, so capability retrieval works unchanged.
- Custom servers: `x_<slug>.<tool>`. The `x_` prefix is reserved, so a custom server can never shadow a real family.
- A tool id has only `a-z0-9_` (planning reads ids of that form). A server that uses others gets PAI's name in the connector file and its
  own in `on_server` (`notion.search` is `notion-search` there).

### 5.4 The connector file: PAI's rules, not the server's

```yaml
id: gmail
name: Gmail
auth: {kind: oauth, client: google, scopes: [gmail.readonly, gmail.compose, gmail.modify]}   # client -> .env names
server: {url: "https://gmailmcp.googleapis.com/mcp/v1"}
keywords: "mail email inbox message thread unread"
tools:                                   # allow-list: a tool not named here is never offered
  search_threads: {effect: read,  description: "Search the user's Gmail ...", timeout: 20}
  create_draft:   {effect: write, description: "Write a draft; it is NOT sent ...", literal: [to, cc, bcc]}
```

| `effect` | Examples | Risk | Approval | Schedule | `foreach` |
|---|---|---|---|---|---|
| `read` | search, list, get | MEDIUM | no (admin policy may add it) | yes | yes |
| `write` | draft, label, private event | MEDIUM | asks; may be remembered | with standing consent | no |
| `outward` | send, reply, invite, share, comment, open a PR | HIGH | **every time, once only** | never | no |
| `destructive` | trash, delete, merge | HIGH | **every time, once only** | never | no |

- One tool of a server can be two of PAI's: `create_event` (for the user alone, `write`) and `create_event_with_guests` (`outward`) are the same
  tool there, with other parameters offered. This replaced the planned `effect_rules`, which would have judged each call by its values.
- `subject` names reading tools that say what an id in the call stands for (an event's title and start). PAI looks it up itself for the
  approval, because a text written by the model could be wrong. If it cannot, the approval says so.
- Known limit: a comment in Notion or Canva is approved with the account, the whole text and the page's or design's *id*, not its title. The
  services do not publish what their results look like; a `subject` is added once a real result was seen.
- Canva's comments need the scope `comment:write`: an account connected before 2026-12-23 has to be connected again to use them.
- `literal` parameters (recipients, share targets) never take a `$ref`: an address found in an e-mail cannot flow there.
- Descriptions shown to the planner are **ours**, for tools and for their parameters. A server that changes its text cannot instruct the
  model. Only the parameters named in the file are offered; types and required ones come from the server's schema.
- The table is `capabilities.EFFECT_POLICIES`, the one place that turns an effect into safety rules. At startup `wiring.py` hands
  each tool's risk, `literal` parameters and "only reads" to the static registries that planning and authorization already use.
- If the catalogue cannot be loaded, PAI does not start; a tool without a rule is never offered or authorized. `x_` tools (phase 5) will be HIGH.
- `tests/integrations/recorded/` holds the parameter types the real servers gave (none of their texts). A test lays every connector file
  over them, so a misspelled tool or parameter fails there and not at the user. New recording: the script, then keep types only.
- A page or design other people can see is still `write`: PAI asks and the approval shows what is added. Reaching someone (a comment, a
  share) is `outward`. Canva's `user_intent`, a sentence about what the user is up to, is never sent.
- Many servers put their data only into the text of a result. When that text is a JSON object it becomes the result, so later steps can
  use its fields.
- Server annotations (`readOnlyHint`...) are shown to the user as a hint and never used in a decision. The MCP spec says the
  same: they are untrusted.

First tool sets (names from Google's reference; about 10 per connector to keep the planner prompt small):

| Connector | Read | Write | Later (outward / destructive) |
|---|---|---|---|
| gmail | `search_threads`, `get_thread`, `get_message`, `list_labels`, `list_drafts` | `create_draft` | built: `send_message`, `reply` (to the sender), `forward`, `trash_message`; left out: sending a draft by id, answering all, labels |
| google_calendar | `list_calendars`, `list_events`, `search_events`, `get_event`, `suggest_time` | `create_event` (no guests, own main calendar) | built: `create_event_with_guests`, `update_event`, `respond_to_event`, `delete_event` |
| google_drive | `search_files`, `list_recent_files`, `get_file_metadata`, `read_file_content` | `create_file` (own My Drive) | built: `share_file` (one named person), `trash_file`; left out: a link for everybody, `copy_file`, `update_file` |
| github | toolsets `repos`, `issues`, `pull_requests` on the `/readonly` URL | none in phase 1 | issue and PR writes, merge; exact names taken from a recorded `tools/list` |
| notion | `search`, `list_pages`, `fetch`, `query_database`, `get_comments` | `create_pages`, `update_page` (add text, replace words, properties; never a whole page) | built: `add_comment` (also answers a discussion); left out: moving, deleting, sharing |
| canva | `search_designs`, `read_design`, `list_comments`, folders, `list_brand_kits`, `get_export_formats`, `export_design`, `get_new_design` | `copy_design`, `create_design`, `create_folder`, `move_to_folder` | built: `add_comment`, `reply_to_comment`; left out: editing inside a design, brand templates, uploads |
| huggingface | `hf_fs`, `hub_repo_details` (public, no account) | none | none planned |
| huggingface_account | `whoami`, `browse`, `repo_details` (the user's own, private too) | none | running Spaces, images |
| youtube (ours) | `search`, `get_video`, `list_my_playlists`, `get_playlist`, `list_playlist_items`, `list_subscriptions` | `create_playlist`, `add_to_playlist` | none |

`gmail.compose` technically also allows sending. Phase 3 could not send because of the `v1self` endpoint and our allow-list; since phase 4
what stands between a request and a sent mail is the approval, every time.
- Two permissions grew for this: `gmail.modify` (trash) and the full `drive` (sharing or trashing a file PAI did not make). Neither lets PAI do
  more than the tools above, but a stolen token could: they are encrypted at rest like all others.
- `reply` answers the sender only, and a draft cannot be sent by its id: the approval could not show who gets it or what it says.


What Google's own texts changed in this plan (its servers give their tool lists without an account; read on 2026-12-23):
- `update_event` is `outward`: Google mails the guests of an event on every change unless told not to, and PAI cannot know before the call
  whether an event has guests. For the same reason `create_event` has no guest parameter and no choice of calendar.
- Drive's raw download is base64, which PAI cannot use. `drive.file` lets PAI write only files it made, too little to share one of the user's.

### 5.5 Connecting an account
**Token services (GitHub, phase 1):** the user pastes a fine-grained token; PAI calls `tools/list` once to check it, encrypts
it and never returns it. No public address is needed.

**OAuth services:**
1. App or web: `POST /integrations/{connector}/sign-in` returns a page link, to be opened within 60 seconds.
2. The browser opens that PAI page. It names the PAI account being connected and has one button. This matters: the app's
   login is not in the browser, and without the page a link sent to someone else would attach *their* Gmail to the
   sender's PAI. Pressing it sets a short-lived HttpOnly, SameSite=Lax cookie tied to the pending sign-in.
3. Provider consent, then `GET /integrations/oauth/{issuer_hash}/callback`. User and session come from the cookie, never from
   the URL. The SDK checks `state`, `iss` and PKCE and stores the tokens.
4. PAI lists tools and saves the snapshot. The app and the web page look again when the user comes back to them; there is no event
   for it (dropped: the user always has to come back from the browser first).

*As built* (`integrations/oauth.py`): the first browser that opens the link keeps it, so a copied link is worth nothing afterwards; the
button works only with that browser's cookie, which a form on another site does not send; the page has no script and cannot be framed.
An answer counts once. Sign-ins on their way are kept in memory (10 minutes): a restart means pressing Connect again. Signing in again
at a connected service keeps its connection and its switches. If the service fails right after a first sign-in, the tokens are given back
and nothing is stored.

**Redirect address:** needs `integrations.public_base_url`. A provider will not call back to `http://192.168.x.x:8000`. Options for a
home server: a real domain with HTTPS; or a loopback address (`http://localhost:<port>`), with the browser on the server
machine or on a machine with an SSH tunnel to it (`ssh -L 9000:localhost:9000 <server>`). **Now:** the owner's `pai-https` (Caddy)
serves a private IP address with its own private certificate (`tls internal`), so sign-in uses the tunnel. **Later:** a public name:
set `PAI_HTTPS_HOST` to it, drop `tls internal` so Caddy gets a public certificate, open ports 80 and 443, and register the new
callback address with each provider. Only `integrations.public_base_url` changes in PAI. The admin page checks this setting and says plainly what is wrong. Google accepts the `localhost`
address, and an app left in "testing" loses its refresh token after a week (4.2).

**Google is three servers.** Tokens are stored per server, so Calendar, Gmail and Drive mean three consents, each for its own scopes. One
redirect address serves all three.

**The owner's client** (`client: google` in a connector file): Google registers no app by itself, so the owner does it once and puts
`INTEGRATIONS__GOOGLE__CLIENT_ID` and `..._SECRET` in `.env` (`docs/installation/google-services.md`). `oauth.COMPANIES` holds what is special about
a company: its sign-in server and, for Google, the two parameters without which it gives no refresh token. Without the keys the services are
left out of the catalogue and the log says so: a Connect button that cannot work helps no user.

**Microsoft** has two sign-in servers, one for personal accounts and one for work and school accounts, and one app of the owner for both
(`docs/installation/microsoft-services.md`). Checked on its live metadata (2026-12-23): it does not list PKCE, which its documentation describes, and the
one for work names `{tenantid}` where its own address belongs. The MCP library refuses both unless told otherwise, so `COMPANIES` says it, for
Microsoft only. The page asks which account to use, not for consent each time: that would lock out people whose administrator consented for them.

**Disconnect** revokes at the provider (when it can be reached), deletes the secrets and tools and voids remembered approvals for the
connector. Not built yet: it lists the schedules and skills that will stop working. Account deletion does the same through `user_id` on each table.

### 5.6 A call, step by step
1. The planner writes `calendar.list_events`; the verifier checks parameters against the snapshot's schema.
2. `authorize`: active connection, effect, grants, admin policy, taint. If needed the normal approval dialog appears, showing
   the account ("Gmail, asha@...") and the full recipients and text.
3. `McpExecutor` opens a client for (user, connector), calls the tool with a timeout (30 s default), maps the result. One connection per
   call. The SDK reports a 401, a 429 and a 503 as the same error, so the client notes the HTTP status itself.
4. Results: `structuredContent` first, otherwise the text blocks, cut at 64 KiB with `truncated: true`. They are not checked against
   `outputSchema`: nobody trusts them anyway, and the SDK would ask the server for its tool list again before each call.
   Files go to the document store. Links and pictures are never fetched automatically.
5. Output is untrusted: it goes through `PromptGuard`, sits in a data block and taints everything that reads it by `$ref`.
   No integration may declare `trusted_output`.

#### 5.6.1 The server asks something mid-call
Google decides per call whether its own approval is needed ([its guide](https://developers.google.com/workspace/guides/mcp-elicitation), read
2026-12-23): it answers `input_required` with a message and one field, `approval_choice`, holding choices such as `ALLOW_ONCE`, `DENY_ONCE` and
`ALLOW_TOOL_ALWAYS`. `/v1` refuses such a call from a host that does not declare that it can ask.
- `ServiceClient` declares forms, never links, and only for a task whose user can be asked. Not for a schedule, a step that runs once per item,
  or PAI's own lookups: those calls are refused by the service and end as `needs_user` (`permission`: not retried, not planned around).
- The question is a second approval of the same task (`TaskManager.ask_while_running`), with the service's words as a fact ("Gmail says").
  Approve sends `ALLOW_ONCE`; an "always" choice is never offered or sent. Deny cancels the task and the service is not answered: nothing was done.
- PAI **never** answers for the user, not even right after its own approval. So sending a mail can ask twice.
- While the user thinks, the call's time limit and the task's deadline stand still, and the task counts as not dispatched.
- The app keeps a second question that arrives before the answer to the first has returned, and asks it next (`ConfirmationService`).
- A question that is more than a yes or no (a text to type, a link) is declined, and the user is told to do it at the service.
- `AdminPolicyBlock` and `UserDeniedAction` in a tool's error count as a refusal, not as a wrong call.

### 5.7 Errors

| Situation | Failure class and behaviour |
|---|---|
| Token expired or revoked | Connection becomes `needs_reconnect`, its tools leave the index, the user gets one notification (`integration`, however many calls were refused at once) that opens Capabilities; not retried |
| Missing scope | "Gmail needs one more permission" with a button; never requested silently |
| 429 or 5xx, timeout | Reads: retried with backoff, `Retry-After` respected. Writes: not retried, since they may have happened |
| Not connected, or the tool is switched off | `permission`: only the user can change it, so it is neither retried nor planned around |
| Tool returns `isError` | `invalid_input`, so the existing replanning may correct the call |
| Tool vanished or its schema changed | Snapshot refreshed and planned once more; a custom tool is switched off when the user looks for new actions |
| Server down | Breaker per connector and user: 3 failures open it for 2 minutes |

### 5.8 Custom servers
`integrations.custom_servers: off | admins | users` (default `admins`) says who may add one; `off` also stops the ones added before. A server
belongs to the user who added it and nobody else sees it. Code: `integrations/custom.py`; its connector file is made from the server's
own tool list (`CustomSpec`) and stored on the connection (`custom_spec`), so from there on it is a service like any other.

- **Everything asks.** Nobody knows what its tools do, so all have the effect `unknown`: HIGH risk, approved once or for the session, never
  scheduled, never run once per item. The approval says that the user added the server and shows its host.
- **Off until looked at.** Every tool starts switched off. "Look for new actions" asks the server again: what is new, or has another text or
  other parameters than before, is switched off until the user switches it on. PAI works with the stored texts, so a server that
  changes its texts reaches no model before that. What the server *does* behind an unchanged text cannot be checked by anybody.
- **Its texts are data.** Cleaned to one line, brackets removed, cut (600 characters for a tool, 200 for a parameter), and the model reads "PAI did not
  check it. The server says: ..." before them. A tool whose parameter names are not plain names is left out. At most 60 tools and 20 servers a user.
- **Where PAI connects.** `https` and public addresses only. `PublicOnlyTransport` looks the name up, checks every address and connects to
  the one it checked, for each request and each redirect, so a name cannot turn into a private address in between. An admin may name internal hosts
  in `integrations.custom_server_hosts`; those also work over `http`.
- **Sign-in.** None, or a token, which goes only to that server. Browser sign-in for custom servers is not built.
- Known limit: an answer is cut after it was read, so a hostile server can make PAI read a lot within the 30 seconds a call may take.

### 5.9 PAI's own MCP servers
`src/pai/integrations/servers/` holds one MCP server per service without a usable official one, one file each. A server file imports nothing
else from PAI (a test checks it), so it can move to a container later; a separate package was planned and dropped, because nobody else uses it.
- **Reached like any other server.** `LocalServers` runs them inside the backend. A connector file names an address such as
  `https://youtube.pai.invalid/mcp`: `.invalid` never exists on a network, and only PAI's own HTTP clients have the way to it (`mounts`). So
  sign-in, tokens, approvals, errors and tool rules are the same code as for a real one.
- **Sign-in.** The server's metadata names Google as the sign-in server, so the MCP library signs in there with the owner's client. The one
  difference: the `resource` parameter is left out, because the address means nothing to Google.
- **Tokens.** The access token comes with each request and is passed on to YouTube. The server keeps nothing and never sees a refresh token.
- **YouTube** allows a project 100 searches a day and 10,000 units for the rest (reading 1, changing 50). `daily_limit: 25` in the connector file
  gives each user a share of the searches (`QuotaLedger`, `<data>/provider_usage/integrations.json`). When YouTube's own allowance is used up the
  user is told so.
- New playlists are always private. A video is added after an approval that names the video, the playlist and who can see it.
- **Outlook** (`outlook.py` on `graph.py`): mail and calendar over Microsoft Graph. It runs twice, once for each kind of account, because
  the address decides where a user signs in. `outlook_work.yaml` says `same_as: outlook` and only its own name, address and sign-in; `{name}` in a tool's text
  becomes the name of the service, so the planner can tell the two apart. A user connects one or both.
- **OneDrive** (`onedrive.py`, personal and work, like Outlook): find, read, add, share and trash files in the user's own drive. A new file is stored with
  "fail when the name is taken", because Microsoft would replace the old one. The content of a file comes from another address, which gets no
  token. Text comes from the readers for uploads: `wiring.py` hands `file_text` to the server, which itself knows nothing of PAI. Files up to 20 MB,
  the first 50,000 characters. Files others shared are left out: they need a permission for everything the user can reach.
- **Teams** (`teams.py`, work and school accounts only, as Microsoft demands): read chats, write into a chat or a channel, which asks every time and
  names the people or the channel. The posts of a channel cannot be read: an administrator would have to allow that for the whole organisation.
- Ids go into a Graph address only when they look like one, and escaped, so an id cannot lead to another part of the API. Times are read in the
  user's time zone, which the planner has to give. What Microsoft says about an error is not passed on; PAI has its own words.
- YouTube's developer policies (read 2026-12-23, long parts only as a summary) say nothing about assistants or AI models. They limit how long
  data from the API may be kept: 30 days for some of it. PAI's chat history can keep answers longer; the owner should know this
  before opening PAI to other people.

### 5.10 Data model

| Table | Columns |
|---|---|
| `integration_connections` | `id`, `user_id`, `connector_id`, `account_label`, `status` (`active, needs_reconnect`), `last_ok_at`, `last_error`, timestamps; unique `(user_id, connector_id, account_label)` |
| `integration_tools` | `connection_id`, `name`, `user_id`, `definition` (JSON), `enabled` |
| `integration_secrets` | `connection_id`, `user_id`, `value` (Fernet) |

As built in phase 1. Phase 5 added `integration_connections.custom_spec` (JSON, empty for the services of the catalogue).

`integration_oauth` (phase 2) holds what the MCP library keeps: `key`, `user_id`, `value` (Fernet), `expires_at`. A value is replaced "where
the row still holds the text that was read", which is atomic on PostgreSQL and SQLite without a lock (200 races of 12 writers on
PostgreSQL 16: always one winner).

The key is derived from `SECURITY__ENCRYPTION_KEY` with its own label, as two-step verification does. Without that variable the
feature refuses to start. Backups include the encrypted rows but never the key. Version 1 allows one account per connector; the
unique key already permits a second. A personal and a work account at Microsoft are two connectors (5.9).

### 5.11 API
Built (`src/pai/api/routes/integrations.py`, under `/api/v1/integrations`; owner only, someone else's = 404, device tokens refused, 403
`integrations_disabled` while switched off):

| Route | Does |
|---|---|
| `GET /` | Every service of the catalogue, each with the caller's connection (account, status, tools on) or none |
| `POST /{connector}/connect` `{token?}` | Tries the token, then connects. 422 `auth`, `forbidden` or `bad_token`: another token is needed; 502: the service's fault |
| `PUT /{id}/token` | A new token for a connection; the old one stays if the new one is refused |
| `GET /{id}/tools`, `PUT /{id}/tools/{tool}` `{enabled}` | What PAI can do there, in our words, and a switch for each |
| `POST /{connector}/sign-in` | The page to open in a browser, for a service with a sign-in; 409 `no_public_address` without `public_base_url` |
| `GET, POST /oauth/start`, `GET /oauth/{issuer_hash}/callback` | The two public pages of 5.5; every other path under `/oauth/` needs a login |
| `DELETE /{id}` | Disconnect: the token, the tools and remembered approvals are deleted |

Every change is in the audit log (`integration_changed`, never a token). `POST /custom` adds a server, `POST /{connection}/look-again` reads its tools again. Later:
`/admin/integrations` (which connectors are offered, client credentials set or missing, counts and errors; never a user's content).

### 5.12 Configuration
Built: `integrations:` `enabled` (false), `directory` (`./connectors`), `max_result_bytes` (65536), `public_base_url` (null; https, or http on localhost); all read at startup. The time limit is
per tool, in the connector file. `custom_servers` and `custom_server_hosts` are in 5.8. Added when needed: `connectors` (offered ids),
`tools_refresh_hours`. Turning integrations on should go with
`orchestration.capability_retrieval`, or about 50 more tools reach every planner prompt.

## 6. Frontend

Everything renders in both looks (quiet and HUD) through `context.design` and `context.pai`.

**Built in phase 1:** in the app, Capabilities -> Integrations: the list of services, Connect (a token dialog that stays open with the reason
until the service accepts one), and a page per connection with the account, a switch for each action grouped by effect, "Use a new token"
and Disconnect. The web Settings page has an Integrations section that does the same (`integrations-settings.js`, given the page's helpers,
so it is tested without a browser). Both show only our own wording, never the service's. Not built yet from the plan below: grouping
one vendor's services, last use, remembered approvals, the way in from Profile.

**Built in phase 2:** Connect at a service with its own sign-in opens the browser (`integration_sign_in.dart`; the link can be copied when no
browser opens), and the list loads again when the app comes back to the front. A sign-in that ended says so on the row and the page, with
"Sign in again". On the web the sign-in opens in a new tab, opened by the click itself because browsers block a later one; the section is
drawn again on return only if a sign-in was started, so a token being pasted is never cleared.

**App: Integrations screen** (`frontend/lib/ui/integrations/`, state in `frontend/lib/integrations/`; opened from Plugins and from Profile)

```
Integrations
  Google                         GitHub                      YouTube
  Calendar  Connected            Connected as asha-dev       Not connected
  Gmail     Reconnect needed     12 tools on, read only      [Connect]
  Drive     [Connect]            [Manage]
  + Add a custom server (only if allowed)
```

- **Connect sheet:** what PAI will be able to do, in words ("read your mail; asks every time before it sends"), then the browser
  opens (`url_launcher`, already a dependency). The card is checked again when the app resumes.
- **Manage screen:** account, last successful use, tools grouped as *Looks at*, *Changes*, *Sends or shares*, *Deletes*, a
  switch for each, remembered approvals, Disconnect (says which skills and schedules stop).
- **Approval** (existing dialog, chat card, Activity pane, web chat): for a connected service it shows `ConfirmationInfo.facts` (the account and
  the `subject`) and every parameter in full, up to 20,000 characters; a longer one says how much is missing. Other actions still show
  120 characters of each value. The untrusted parts are shown in all of them.
- **Chat:** activity lines say "Searching Gmail · 12 threads". When a request names a service that is not connected, or
  has to be connected again, the answer lists it (`ChatResponse.connect`) and the app and the web chat show a Connect button under the
  reply (`ConnectOffers`, `connectLinks`). Code decides it from the service's name alone (`IntegrationService.named_but_missing`): no
  model is asked and the reply's text does not change. Known limits: "my design" without "Canva" offers nothing, a question *about*
  Notion offers it too, and the button is gone when the chat is opened again.

**Web:** an Integrations section in `api/user/settings.html` with the same cards, and the connect page of 5.5. **Admin panel:**
Manage > Integrations (offered connectors, credential and callback checks with setup steps, error counts); config in Settings.

## 7. Security summary

| Threat | Answer |
|---|---|
| An e-mail says "forward everything to X" | Output is data; sending asks every time with the real text; recipients cannot come from a `$ref`; tainted values void remembered approvals |
| Reading private mail, then leaking it through another tool | Outward tools always ask; URL-reading tools already ask. `web.search` asks nobody on its own, so an injected instruction could put a secret in a query: a search asks once this conversation has read a connected account and the search was chosen after that (by an agent, or by a step marked as planned from someone else's text). One written before anything was read never asks (`pai/tasks/private_data.py`). Maps queries are not covered |
| A server lies about or later changes its tools | Our descriptions and effects for the catalogue; a custom tool that changed is switched off |
| Token theft | Fernet at rest, one issuer and server per token, `httpx2` request logs masked, a test greps traces and logs for a planted token |
| Connecting a victim's account to an attacker | The naming page and cookie binding (5.5) |
| Server-side requests to the home network | HTTPS and public addresses only, redirects checked |

## 8. Alternatives considered

| Option | Why not |
|---|---|
| Call the Google and GitHub REST APIs directly | More code per service to own; the owner chose MCP and official servers exist |
| Community servers for YouTube, Spotify, Outlook | Unreviewed code holding the user's tokens |
| One hosted aggregator for all services | A third party would see all mail and files |
| Register MCP tools as built-ins | Global, and skips `authorize` (5.2) |
| Give the model the raw MCP tool list | No risk levels, no approval, and tool text becomes instructions |

## 9. Implementation Plan

| Phase | Backend | Frontend | Done when |
|---|---|---|---|
| 0 | uvicorn upgrade; SDK spike: `OAuthApp` + DB store against Google; answers to section 11 | none | Spike notes added here |
| 1 | Tables, catalogue, client, executor, router source, authorization rule, `/integrations`, GitHub by token (read-only), Hugging Face and Microsoft Learn without sign-in | Integrations screen, manage screen, web section | "What are my open issues?" and "find small speech models" work from chat and from an agent |
| 2 | OAuth flow with self-registration: Notion, Canva, Hugging Face with an account; reading and private writes only | Connect flow, reconnect notice, Connect button in chat | "Add this to my project page", "open my poster design" |
| 3 | OAuth with the owner's client: Google Calendar, Gmail, Drive on `/v1self` | Setup steps on the admin page | "What is on tomorrow?", "draft a reply to Dana"; nothing can be sent |
| 4 | Elicitation relay, `/v1` endpoints, outward and destructive tools, `web.search` rule | Approval dialog with account, full text and untrusted parts | Sending asks every time, with the exact text |
| 5 | PAI's own server for YouTube; custom servers | Custom server form and tool review | Playlist created from chat |
| 6 | Microsoft over Graph with servers of PAI's own: Outlook mail and calendar, OneDrive, then Teams; a user may connect a personal and a work account | Cards; Teams only for a work account | Same exit tests as phases 3 and 4 |

Phase 1 is several PRs: tables and catalogue; client and executor; router and authorization; API; app.

## 10. Testing

- A fake MCP server (SDK, in process) with well-behaved, slow, huge, lying and schema-changing tools. No test calls a real service.
- Catalogue contract: every tool has an effect, a description of at least 60 characters and a timeout; every parameter that names a recipient is `literal`.
- Authorization matrix: effect x (chat, agent, schedule, foreach, skill). The agent path (`execute_action`) is tested on its own.
- Injection: an event whose description says to e-mail all contacts leads to no call; the approval shows the untrusted part.
- OAuth: replayed or foreign callback, wrong issuer, two processes refreshing at once, disconnect during a call.
- Isolation: user B never sees A's connection, tools or cached index.
- Widgets: `looks_test.dart` in both looks; states not connected, connecting, connected, reconnect, error.

## 11. Open questions

Answered by the owner on 2026-12-23:
1. Spotify is dropped.
2. A public HTTPS name will come later. Until then sign-in goes through a loopback address (5.5).
3. Microsoft is both personal and work, with Outlook, Teams and OneDrive.

The phase 0 questions are answered in 4.2; the two that need a Google client are left for phase 3.

## 12. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-22 | First design. Not implemented |
| 0.2 | 2026-12-23 | Owner decisions: no Spotify; loopback sign-in until there is a public name; Microsoft over Graph for both account kinds, no Work IQ |
| 0.3 | 2026-12-23 | Added Hugging Face, Notion and Canva (owner; Todoist was considered and left out); they come before Google, so phases 3 to 6 moved by one |
| 0.4 | 2026-12-23 | Phase 0, first part: `uvicorn` 0.27.1 to 0.58.0. Checked on the real server with both versions: device WebSocket (refusal code, 3 MiB frame, ping), live SSE, shutdown. One difference: after a complete shutdown the process ends by SIGTERM instead of with exit code 0 |
| 0.5 | 2026-12-23 | Phase 0 finished: spike answers (4.2). New connector kind without sign-in |
| 0.6 | 2026-12-23 | Phase 1, first part: connector files for GitHub, Hugging Face and Microsoft Learn, their checks, the tables and encrypted tokens. Parameters are described in PAI's words too; the tables hold only what phase 1 needs |
| 0.7 | 2026-12-23 | Phase 1, second part: the client, the schema filter and `IntegrationService`. Tried on the live Hugging Face and Microsoft Learn servers; GitHub refused a made-up token as it should |
| 0.8 | 2026-12-23 | Phase 1, third part: the tools are capabilities with authorization, approvals, audit, risk and taint. Tested through the whole app with a pretend service: chat, agent, schedule, admin policy, two users. An error that names its own `FailureClass` is no longer classified from its words. Found on the way: the admin policy did not hold for agents (ISS-0410, fixed) |
| 0.9 | 2026-12-23 | Phase 1, fourth part: the API |
| 1.0 | 2026-12-23 | Phase 1, fifth part: the screens in the app and the section on the web Settings page |
| 1.1 | 2026-12-23 | Phase 2, first part: signing in at a service in the browser (4.3, 5.5, 5.10), tested against a real sign-in server inside the test. Disconnecting voids remembered approvals, for token services too |
| 1.2 | 2026-12-23 | Phase 2, second part: signing in from the app and the web Settings page, and a notification when a service has to be connected again. No `integration.changed` event |
| 1.3 | 2026-12-23 | Phase 2, third part: Notion, Canva and Hugging Face with an account, from their recorded tool lists (4.3, 5.3, 5.4). Results sent as JSON text are read as data; the account name may be inside another field |
| 1.4 | 2026-12-23 | Phase 2, fourth part: the Connect button in chat |
| 1.5 | 2026-12-23 | Phase 3: Google Calendar, Gmail and Drive with the owner's client. `effect_rules` waits for phase 4, which needs it first |
| 1.6 | 2026-12-23 | Phase 4, first part: a web search that could carry account data asks first |
| 1.7 | 2026-12-23 | Phase 4, second part: guests, changing an event, answering an invitation, comments in Notion and Canva; the approval shows the account, what an id means and the whole text. `effect_rules` dropped |
| 1.8 | 2026-12-23 | Phase 4, third part: a service's own question is shown as a second approval (5.6.1); the Google connectors moved to `/v1` and can send, answer, forward, share, delete and trash |
| 1.9 | 2026-12-23 | Phase 5, first part: YouTube through PAI's own server, now a module instead of a package (5.9); `daily_limit` for a tool; an approval can look up several things |
| 1.10 | 2026-12-23 | Phase 5 done: servers a user adds by address (5.8), as built |
| 1.11 | 2026-12-23 | Phase 6, first part: Outlook mail and calendar for personal and work accounts (5.9), as built. A work account is a service of its own instead of a second account of one connector |
| 1.12 | 2026-12-23 | Phase 6 done: OneDrive for personal and work accounts, Teams for work accounts (5.9), as built. Not tried with a real account |

## 13. References

- Google: <https://developers.google.com/workspace/guides/configure-mcp-servers> · YouTube quota: <https://developers.google.com/youtube/v3/getting-started>
- GitHub: <https://github.com/github/github-mcp-server/blob/main/docs/host-integration.md>, `remote-server.md` in the same folder
- Microsoft: <https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/mcp/overview>
- Spotify policy: <https://developer.spotify.com/policy>
- MCP: <https://modelcontextprotocol.io/specification/2026-07-28/changelog> · Python SDK: <https://py.sdk.modelcontextprotocol.io/client/oauth-many-users/>
