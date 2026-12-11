# Issue verification by reproduction (2026-12-11)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-007 |
| Title | Dynamic reproduction of the "needs verification" and read-from-code High/Medium findings in ISSUES.md |
| Module | [00 Project foundation](README.md) |
| Status | Approved (evidence record) |
| Implementation status | Verified: every section below names the script that was run and its output (all in-process, temp state, no network, no stack, no credentials) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [ISSUES.md](../ISSUES.md), [browser_plugin](../02_plugin_system/browser_plugin.md), [watchers](../11_agents_and_automation/watchers.md), [agent_tools_and_safety](../11_agents_and_automation/agent_tools_and_safety.md), [websocket_architecture](../04_communication/websocket_architecture.md), [redaction_and_sensitive_data](../07_observability/redaction_and_sensitive_data.md) |
| Implementation references | the files named per section |

## 2. Method and limits

Scripts were run from the repo root with `.venv/bin/python` (`PYTHONDONTWRITEBYTECODE=1`), scratch code outside the repo. HTTP/WebSocket checks use
`create_app(Config(), SimpleNamespace(...))` with temp SQLite and `SECURITY__JWT_SECRET` set, driven by Starlette `TestClient` (lifespan not run) or a real
`uvicorn.Server` on a loopback port. Missing: `playwright` (stubbed), a NATS server (reasoned plus a simulated echo), a live stack. Where a result depends on a fake, it says so.

## 3. Summary

| Issue | Result | One line |
|---|---|---|
| ISS-0028 | CONFIRMED | camelCase manifest params are never converted; `browser.book` always fails, `fillForm` never submits, `navigate` ignores `waitUntil` |
| ISS-0056 | CONFIRMED | span/trace `error` text reaches the JSONL, causal graph, diagnosis and admin-AI tool output unredacted |
| ISS-0077 | CONFIRMED | `(a\|aa)+$` and `(a?){30}a{30}` pass both validators; 32 chars take 1.85 s, doubling every ~2 chars; no timeout anywhere |
| ISS-0078 | CONFIRMED | agent path (`execute_action`) runs an ask-first built-in with no dialog; the planner path pauses |
| ISS-0106 | CONFIRMED | unauthenticated WebSocket accepted; 300 MiB of audio frames grew RSS by about 540 MiB; middleware does not cover websockets |
| ISS-0008 | CONFIRMED | `network.check` denied for both `{host,port}` and `{url}`; nothing sets `network_hosts` |
| ISS-0009 / 0029 | CONFIRMED | `PluginGuard.check` has no caller and raises `AttributeError`; trust table gates nothing |
| ISS-0030 | CONFIRMED | reload route fails an in-flight install as `server_restarted`, reports `plugin_count` 0 |
| ISS-0031 | CONFIRMED (High in effect) | another user rewrote the owner's device plugin state through `reconcile` |
| ISS-0015 | CONFIRMED | device tokens are stateless; refresh works for a device that does not exist and chains forever; deleting a device does not stop its token |
| ISS-0110 | PARTIAL | double delivery shown with a fake echoing client; the real NATS echo default is not run |
| ISS-0111 | CONFIRMED | handler-publish deadlock reproduced with a small queue; an outside publish then blocks too |
| ISS-0059 | PARTIAL | stores return other users' rows when no user filter is given; every `MemoryManager` call site passes one |
| ISS-0097 / 0107 | CONFIRMED, worse than stated | with `access_log=False` (as `pai` runs) uvicorn still logs the WebSocket URL with the JWT |

## 4. ISS-0028: browser_linux camelCase vs snake_case

**Result: CONFIRMED.** There is no conversion layer: `PythonPluginAdapter.invoke` (`device/src/pai_device/plugins.py:408-430`) hands the parameters dict straight to
`plugin.invoke`; a grep of `src/pai` and `device/src` for camel/snake conversion finds none. The plugin was loaded from
`plugin_registry/plugins/browser/1.0.6/linux/artifact/browser_plugin.py` with a stub `playwright.async_api`, and called through the real adapter's `invoke`
(`/tmp/.../repro/r28.py`):

```
browser.navigate {'url','waitUntil':'networkidle'}      -> ok, page.goto called with wait_until='domcontentloaded'  (waitUntil ignored)
browser.fillForm {'url',fields,'submitSelector':'#go'}  -> ok, click never called, "submit": null                    (form never submitted)
browser.book {'startUrl':..., steps:[...]}              -> {"ok": false, "error": "missing_required_param", "message": "Missing required parameter: start_url"}
```

The adapter turns the `KeyError` into `missing_required_param`, so the symptom is a failed `browser.book` rather than a crash. Further mismatches found while reading
the same two files (not run): manifest step `ms` vs code `seconds` (`browser_plugin.py:240`); manifest enum lists `screenshot` which `_book` has no branch for
(silently ignored) and the code handles `select`, which the manifest does not list. Suggested fix: read both spellings in the plugin or rename the manifest, and add a conformance test that every manifest property is read by the code.

## 5. ISS-0056: trace error text unredacted

**Result: CONFIRMED.** `r56.py`: real `TraceStore(persist_dir=tmp)`, `Tracer.start_trace` and `tracer.span`, an exception and a `set_error` carrying
`password=hunter2 Authorization: Bearer abc.def.ghi sk-ABCDEF...`.

```
file contains hunter2: True | Bearer abc.def: True | sk-: True
graph failures: [('...', 'RuntimeError: login failed password=hunter2 Authorization: Bearer abc.def.ghi sk-ABCDEF1234567890ABCDEF1234'), ...]
diagnose evidence: "... failed with: RuntimeError: login failed password=hunter2 ..."
admin-AI trace_errors: {"errors": [{"span": "dag.task:t1", "error": "RuntimeError: login failed password=hunter2 ..."}]}
```

Cause: `Span.__exit__` and `TraceSession.__exit__` (`tracer.py:125,184-195`) store `f"{exc_type.__name__}: {exc_val}"` in `TraceEvent.error`; only attributes go through `_clip` (redact + truncate). Fix: `redact_text` on `error` in `TraceStore.append` (covers `Tracer.record_span`/`close_lifecycle` too).

## 6. ISS-0077: watch ReDoS

**Result: CONFIRMED.** `r77.py` imports the server `check_pattern` and the device `_patterns`:

```
'(a|aa)+$'      server: ACCEPT device: ACCEPT        '(a+)+$' reject/reject      '(.*a){12}x' reject/reject
'(a|a)*$'       ACCEPT/ACCEPT                        '(a?){30}a{30}' ACCEPT/ACCEPT
(a|aa)+$ on "a"*n+"!":  24 -> 0.03 s   28 -> 0.23 s   30 -> 0.69 s   32 -> 1.85 s
```

Growth is exponential (about x2.7 per 2 characters). The device caps a line at `MAX_LINE = 2000` (`checks.py:14`), so a 40-character run already takes tens of seconds. Both
validators use the same `_CATASTROPHIC` regex, which only catches a quantifier inside a group followed by a quantifier, not alternation overlap or `{n}` of optional atoms.
There is no timeout: `runner.check_once` calls `asyncio.to_thread(evaluate, ...)` with no `wait_for`, and a running thread cannot be cancelled. Precondition: the watched log must contain a long matching run (the pattern alone is not enough), so exploitability needs influence over the log text. Fix: the `regex` package with `timeout=`, or a restricted grammar.

## 7. ISS-0078: execute_action skips the ask-first gate for built-ins

**Result: CONFIRMED.** Harness (`h78/test_78.py`): the real consent-test kit (real `SecurityManager` authorization pipeline, real `TaskManager`, fake device socket), a selector that routes like a
built-in (`requires_device=False`), `confirming_builtins["image.describe"]` set as `app_context.py:476` does, and a hand-built `TaskOrchestrator` as in `tests/orchestration/test_idempotency.py`.

```
RUN path            -> paused, confirmation: True, device invokes: 0
EXECUTE_ACTION path -> {'status': 'completed', ...}, new device invokes: 1; task.requires_confirmation: False
```

Cause: `confirming_builtins` is consulted only in `TaskManager.run` (`tasks/manager.py:697`); `execute_action` (`orchestrator.py:1372-1425`) goes `create_task` -> `submit` and only calls `apply_authorization` for
`target.requires_device`. Fake limits: the executor and the built-in selection are faked (the gate decision does not depend on them). Agents are the only `execute_action` callers with `agent_id`, so an agent with
the built-in in its tools runs `image.describe`, `document.generate_*`, `document.ocr` (vision engine), web readers, `transfer.send` without asking. Fix: move the confirming-builtin check into a shared method used by both paths, and add a test in `tests/agent`.

## 8. ISS-0106: unauthenticated WebSockets

**Result: CONFIRMED.** `r106.py` against the real `create_app`:

```
HTTP GET /api/v1/devices without token -> 401
WS /api/v1/devices/ws/translate connected with NO token; rss 203 MB -> after 300 x 1 MiB base64 audio frames: 745 MB
WS /api/v1/devices/ws/permissions accepted an unauthenticated message
```

`AuthMiddleware` is a `BaseHTTPMiddleware` and does not run for the `websocket` scope, so each WebSocket route must authenticate itself; these two do not (`devices.py:888-909`). `translate` does `audio_buffer += b64decode(...)` with no cap (the 540 MiB growth includes the test client's own queue, so the exact ratio is not meaningful, the lack of a bound is). `permissions` logs client messages at INFO. Fix: delete both (no callers) or authenticate and cap. Note this is also the reason every other websocket handler must do its own check; see ISS-0097.

## 9. ISS-0008: network scope always denies

**Result: CONFIRMED.** `h78/test_8.py` runs the real `SecurityManager.authorize` with the shipped `system_server` manifest capability `network.check` (permission `network`):

```
DECISION {'host': 'example.com', 'port': 443}      -> deny | Network permission requires a url
DECISION {'url': 'https://example.com'}            -> deny | No network hosts configured
scope direct, allowlist ['example.com'] + url      -> allowed (the only passing combination)
```

`grep network_hosts src` shows only the model field (`authorization/context.py:22`) and the reader; no code fills it (`ScopeContext.from_execution_context` reads it from `ExecutionContext.metadata`, which nothing populates). So `network.check` and every other `network`-permission capability is unusable through the authorization pipeline. Fix: derive hosts from configuration or per-capability parameters, and accept host/port.

## 10. ISS-0009 / ISS-0029: PluginGuard never called

**Result: CONFIRMED.** `grep -rn "PluginGuard\|plugin_guard"` shows construction (`app_context.py:299`), the orchestrator attribute, and `trust_device`/`untrust_device` in `devices.py:588,598`; `.check` has no caller. `r9.py`:

```
PluginManager has lookup_capability: False
PluginGuard.check -> AttributeError 'PluginManager' object has no attribute 'lookup_capability'
```

So the shell prefix check described in CLAUDE.md runs only on the device (`GoalDecomposer._check_precondition` has no live caller either, ISS-0029), and `/trust` gates nothing.

## 11. ISS-0030: plugin reload fails in-flight operations

**Result: CONFIRMED.** `r30.py` creates a real `PluginOperations` over temp SQLite, a `requested` install, then runs the two statements of the route (`pm._catalog.clear(); await pm._on_initialize()`):

```
before reload: requested
after reload route body: failed {'code': 'server_restarted', ...} | plugin_count: 0
```

`PluginManager._on_initialize` calls `operations.start()` (`manager.py:69`), which closes every active operation. `_catalog` is assigned only in `__init__` (`manager.py:41`), so `plugin_count` is always 0.

## 12. ISS-0031: reconcile has no ownership check

**Result: CONFIRMED, and it is a cross-user write.** `r31.py`: real `create_app`, the real `DevicePluginRepository.reconcile` on temp SQLite, a `PluginManager` stand-in that only forwards to it, two valid login tokens:

```
owner A  POST /api/v1/plugins/device/devA/reconcile {files 1.0.0 enabled} -> 200 added ['files']
user B   POST same URL, plugins: []                                        -> 200 removed ['files']
no token                                                                   -> 401
```

Any logged-in user who knows (or guesses) a device id can mark another user's plugins uninstalled or insert rows for a device that is not theirs (the route does not even check the device exists). Device ids are random, so exploitation needs the id, but the id is shown in several API responses and logs. Fix: `_owned_device(context, user_id, device_id)` plus `enforce_device_scope`, as the sibling `permissions` route does.

## 13. Device token revocation (ISS-0015)

**Result: CONFIRMED.** `decode_device_token` is a pure JWT decode (`device_scope.py:43-54`): no database lookup of the device or user. `r15.py` with a `SimpleNamespace()` context (no device manager, no database at all):

```
refresh for a device that exists nowhere: 200, new token issued: True
refresh chain (token from refresh refreshes again): 200
```

So deleting a device (`DELETE /devices/{id}`) only revokes its enrollment secrets (`devices/enrollment.py:52`), not its tokens; a stolen device token can renew itself indefinitely and keeps its allowed routes (`device_path_allowed`, which includes `plugins/device/{dev}/reconcile` and transfers) until the signing secret changes. Routes that load the device row fail for it afterwards, so the exposure is routes that never look it up. Fix: check the device row (and user active) in `AuthMiddleware` for device tokens, or store a token id per device.

## 14. Event bus: double NATS delivery (ISS-0110) and deadlock (ISS-0111)

**Double delivery: PARTIAL.** `publish` enqueues locally and then publishes to NATS (`bus.py:249-255`); `_start_nats_listener` subscribes to `>` and enqueues every message (`bus.py:520-538`) with no origin check;
`nats.connect(...)` (`bus.py:129`) does not pass `no_echo`, and NATS delivers a client's own messages to its own matching subscription by default. With a fake client that echoes (`rbus.py`): `ECHO sim: handler calls for ONE publish: 2`. The real server echo was not run (no NATS); it follows from the documented client default.

**Deadlock: CONFIRMED.** `rbus.py` with `EventBusConfig(max_queue_size=3)` (default is 1000): one handler that republishes while the queue is full:

```
DEADLOCK: queue size after 1s: 3, handled: 0 -> stuck
outside publish blocks (timeout 1s)
```

`_process_events` awaits the handler; the handler awaits `queue.put` on the full queue, which only the same worker can drain. In production it needs 1000 queued events, so it is a load failure, not a steady-state one. Fix: `put_nowait` with drop/metrics when called from a handler, or dispatch handlers as tasks.

## 15. ISS-0059: per-user isolation in the stores

**Result: PARTIAL.** `r59.py` with real `LongTermMemory` (temp SQLite) and `VectorStore` (fallback backend, no embeddings needed), two users:

```
LT retrieve(no user_id): [('pref.pin','bob'), ('pref.color','alice')]        LT retrieve(alice): 1
Vector search(no where): ['alice secret plan alpha', 'bob secret plan beta']  search(where user_id=alice): ['alice secret plan alpha']
```

Both stores return other users' rows when called without a filter. Every `MemoryManager` call site passes one (`manager.py:440,943` `where={"user_id": ...}`), and `recall` returns empty without a user; so no leak through `MemoryManager`, only a missing guard at the store level for future callers. Chroma backend not run (not needed to show the missing guard).

## 16. ISS-0097 / ISS-0107: token in the URL and logs

**Result: CONFIRMED, and the stated mitigation is wrong for WebSockets.** `r97.py` runs a real `uvicorn.Server` on loopback with `log_config=None` and a captured handler:

```
access_log=True : "WebSocket /api/v1/devices/ws/translate?token=<JWT>" [accepted]   and   "GET /api/v1/health?token=<JWT> HTTP/1.1" 404
access_log=False: "WebSocket /api/v1/devices/ws/translate?token=<JWT>" [accepted]
```

`pai` sets `access_log=False` (`main.py:25`), which removes only the HTTP line; the WebSocket accept line is written by uvicorn's `uvicorn.error` logger at INFO and carries the full query string, including the 7-day login JWT on the device, chat-status and voice sockets. `LoggingMiddleware` redacts the query for HTTP only (`scope["type"] != "http"` returns early). Anyone who can read the server log can replay the JWT. Fix: single-use tickets as terminal and channels already do, or a log filter on `uvicorn.error`.

## 17. Not covered

Real NATS, a live stack, Chroma, and the Flutter/Kotlin clients were not run. The ISS-0078 harness fakes the device and the built-in selector, so it proves the gate decision only.
