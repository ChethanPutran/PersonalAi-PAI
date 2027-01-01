# Testing PAI capabilities through the REST API

How to drive and check the backend with plain HTTP, without the app: channels (live logs), file transfers, plugins,
device switches, chat/tasks, watches and traces. Every recipe here was run against the dev stack
(`compose.dev.yaml`); the response shapes below are what the server returned.

All paths are under `/api/v1`. Run commands from the repo root. Use `.venv/bin/python` for the Python snippets.

## 0. Setup (do this once per shell)

```bash
export PAI_URL=http://localhost:8000/api/v1
export PAI_EMAIL=you@example.com          # a real account on this backend; never commit credentials
export PAI_PASSWORD=...

# Token (valid for days). `is_admin` in the reply tells you if admin routes work.
export T=$(curl -s -X POST $PAI_URL/auth/login -H 'Content-Type: application/json' \
  -d "{\"email\":\"$PAI_EMAIL\",\"password\":\"$PAI_PASSWORD\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
export AUTH="Authorization: Bearer $T"
```

### The device header

Most "do something on a device" routes need `X-PAI-Device-Id: <one of YOUR device ids>`. It says which device the
request comes from. It matters: a request from a device to itself skips that device's "remote" switch, a request from
another device needs it (see section 3), and `POST /transfers` uses it as the **sender**.

```bash
# Your devices (id, name, status, platform, ...). The user id is in the login reply.
curl -s -H "$AUTH" $PAI_URL/devices/list/<user_id>
export DEV=<id of the device you are acting as>      # e.g. your desktop
export SRV=<id of the server device>                 # e.g. the pai-device container
export HDEV="X-PAI-Device-Id: $DEV"
```

> **Which machine is a device?** A device id points at the machine running that agent. A file path in a request is
> read **on the sending device**, not on the machine where you type `curl`. If you create a test file on the wrong
> machine you get "the file does not exist on this device". Check `hostname` against the device's `hostname`.

### Python helper used below

```python
import asyncio, httpx, json, os
B = os.environ["PAI_URL"]
async def client():
    c = httpx.AsyncClient(base_url=B, timeout=60)
    t = (await c.post("/auth/login", json={"email": os.environ["PAI_EMAIL"], "password": os.environ["PAI_PASSWORD"]})).json()["access_token"]
    c.headers.update({"Authorization": f"Bearer {t}", "X-PAI-Device-Id": os.environ["DEV"]})
    return c
```

## 1. Health and what is running

```bash
curl -s $PAI_URL/system/health                    # {"status":"healthy",...}, no auth
curl -s -H "$AUTH" $PAI_URL/system/status         # components, devices, executors
docker logs --tail 100 pai-backend 2>&1 | sed 's/\x1b\[[0-9;]*m//g'     # strip colours
```

## 2. Channels: live logs of a device file (`log.tail`)

Needs, all of them: the **Files plugin enabled** on the device, the log's folder inside that plugin's
`allowedPaths`, the device's **log streaming switch** on, the device online.

```bash
# switch (owner only): read it, turn it on
curl -s -H "$AUTH" $PAI_URL/devices/$SRV/log-streaming
curl -s -X PUT -H "$AUTH" -H 'Content-Type: application/json' -d '{"allow_log_streaming":true}' $PAI_URL/devices/$SRV/log-streaming
```

Open a channel, take a one-time ticket, read the WebSocket, close it:

```python
async def main():
    c = await client()
    r = await c.post("/channels", json={"device_id": os.environ["SRV"], "kind": "log.tail",
        "params": {"path": "/home/pai/.pai/logs/http.log", "backlog_lines": 20, "follow": True}})  # follow:false = snapshot
    r.raise_for_status(); cid = r.json()["id"]                         # chn_...
    ticket = (await c.post(f"/channels/{cid}/ticket")).json()["ticket"]  # single use, short lived
    import websockets
    ws_base = B.replace("http", "ws", 1)
    async with websockets.connect(f"{ws_base}/channels/{cid}/stream?ticket={ticket}") as ws:
        for _ in range(30):
            f = json.loads(await asyncio.wait_for(ws.recv(), 30))
            print(f["type"], f.get("state") or [i["text"] for i in f.get("items", [])][-1:])
    await c.delete(f"/channels/{cid}")                                  # always close it
asyncio.run(main())
```

Expected frames: `hello`, `state` requested -> opening -> live, `data` (the backlog, then new lines as they are
written), and `closed`. `GET /channels` lists yours; `GET /devices/{id}/channels` lists one device's active ones.

| Symptom | Cause |
|---|---|
| 409 / refusal naming the switch | the device's `allow_log_streaming` is off |
| refusal about the folder | the path is outside the Files plugin's `allowedPaths` on that device (section 4) |
| refusal about the plugin | Files plugin (`files` / `files_server` / `files_android`) not installed or disabled there |
| `path: ... must not contain '..'` | paths must be absolute or start with `~` |
| WebSocket closes 4401 | ticket missing, used already or expired: request a new one |

## 3. Device switches (remote access, logs, terminal)

Off by default, owner only, audited. Each is per device.

```bash
curl -s -H "$AUTH" $PAI_URL/devices/$SRV/remote-access              # allow_remote_install / allow_remote_invoke
curl -s -X PUT -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"allow_remote_install":true,"allow_remote_invoke":true}' $PAI_URL/devices/$SRV/remote-access
curl -s -H "$AUTH" $PAI_URL/devices/$SRV/terminal-access            # allow_terminal
```

If a request from device A to device B is refused as "not found", B's switch for that action is off (fail closed).

## 4. Plugins: install, enable, settings

```bash
curl -s -H "$AUTH" $PAI_URL/plugins/catalog                                   # what exists
curl -s -H "$AUTH" $PAI_URL/plugins/device/$SRV/installed                     # what a device has
curl -s -H "$AUTH" $PAI_URL/plugins/device/$SRV/files_server/config           # schema, values, defaults, effective
```

**Install** is a tracked operation, not a blocking call: it returns an `operation_id` at once.

```bash
OP=$(curl -s -X POST -H "$AUTH" -H "X-PAI-Device-Id: $SRV" -H 'Content-Type: application/json' \
  -d "{\"device_id\":\"$SRV\",\"version\":\"1.0.3\"}" $PAI_URL/plugins/browser_linux/install | python3 -c 'import sys,json;print(json.load(sys.stdin)["operation_id"])')
watch -n2 "curl -s -H '$AUTH' $PAI_URL/plugins/operations/$OP"                # status: requested ... installing ... succeeded|failed
docker logs -f pai-device 2>&1 | grep -i "pip\|post_install"                  # the device streams dependency/postInstall output
```

A plugin's `dependencies` (pip) and `postInstall` (e.g. the Chromium download) are read **from its manifest** and run
**by the device agent** as the agent's user, once, stamped in `<plugin dir>/.deps-installed`; a failure leaves no
stamp so the next start retries. Anything needing root (apt libraries) must be in the device image
(`docker/Dockerfile.device`). A new plugin row starts **disabled on the device**: enable it after installing.

```bash
curl -s -X POST -H "$AUTH" -H "X-PAI-Device-Id: $DEV" -H 'Content-Type: application/json' \
  -d "{\"device_id\":\"$SRV\"}" $PAI_URL/plugins/browser_linux/enable          # also enables it for the account
```

**Settings** (folders, read-only, ...) replace the whole stored value for the keys you send, so include the existing
entries. The reply has `"delivered": true` when the device got it live.

```bash
curl -s -X PUT -H "$AUTH" -H "$HDEV" -H 'Content-Type: application/json' \
  -d '{"values":{"allowedPaths":["/tmp/pai","/data/pai","/home/pai/.pai/logs"]}}' \
  $PAI_URL/plugins/device/$SRV/files_server/config
```

## 5. File transfer between devices

Needs the Files plugin enabled on **both** devices, both online, remote-use allowed (or the request comes from one of
them), the source path inside the sender's allowed folders, the destination inside its allowed folders or its inbox.
Limits: 1 GiB, one file, 5 in flight. State is in memory: a backend restart forgets in-flight transfers.

```python
async def main():
    c = await client()                                    # X-PAI-Device-Id = DEV = the SENDER
    r = await c.post("/transfers", json={"to_device": os.environ["SRV"], "path": "/home/me/Documents/test_transfer.txt"})
    r.raise_for_status(); tid = r.json()["id"]            # xfer_...
    while True:
        await asyncio.sleep(1)
        v = (await c.get(f"/transfers/{tid}")).json()
        print(v["status"], v["summary"])                  # requested -> uploading -> downloading -> done | failed
        if v["status"] in ("done", "failed", "cancelled", "expired"):
            print(v.get("saved_as") or v.get("error")); break
asyncio.run(main())
```

Verify on the receiver: `docker exec pai-device ls -l "/home/pai/PAI Transfers/"` (default inbox on a server device) and
compare `sha256sum`. `POST /transfers/{id}/cancel` stops one. The `summary` text carries the plain-words refusals
("this device will not send that file: that location is not in the folders you allowed...").

## 6. Chat, tasks and approvals

```bash
curl -s -X POST -H "$AUTH" -H "$HDEV" -H 'Content-Type: application/json' \
  -d "{\"device_id\":\"$DEV\",\"message\":\"What can you do?\"}" $PAI_URL/chat
```

`POST /chat` plans, runs and replies in one call. An action that needs approval (browser, shell, file transfer from
chat, ...) **pauses until a person approves it in the app**, then the call continues; it fails with
"Execution exceeded 120s" if nobody does. Approving is the user's decision: `POST /tasks/{id}/confirm`
(`{"scope":"once"}`) and `POST /tasks/{id}/deny` exist for the app, and `POST /approvals/{group_id}` for several steps at
once (`{"approve":[...],"decline":[...]}`, task ids from `GET /approvals`). **Do not script them to approve your own test
requests, and never from an agent or CI that is not the user.** To test an approval-gated capability, send the request,
approve it by hand in the app, and read the result.

```bash
curl -s -H "$AUTH" $PAI_URL/tasks                      # your tasks: status, capability, executor_id, error
curl -s -H "$AUTH" $PAI_URL/tasks/<task_id>
```

## 7. Watches

Created by chat ("tell me when the job on <device> fails"), read and managed here:

```bash
curl -s -H "$AUTH" $PAI_URL/watches
curl -s -X POST -H "$AUTH" $PAI_URL/watches/<id>/stop
curl -s -X DELETE -H "$AUTH" $PAI_URL/watches/<id>
```

## 8. Tracing: why did a request do that?

Every request writes a span trace: `data/traces/<YYYY-MM-DD>/<request_id>.jsonl` in the backend container
(`docker exec pai-backend ls -t /app/data/traces/$(date +%F) | head`). The request id is in the log line
`Orchestrating request=<id>`. Summarise one:

```bash
docker exec -i pai-backend python -I - <<'EOF'
import json
for l in open("/app/data/traces/2026-12-07/<request_id>.jsonl"):
    d = json.loads(l)
    a = d.get("attributes") or {}
    print(d.get("name"), d.get("duration_ms"), json.dumps(a)[:300])
EOF
```

(`docker exec -i` is required for the heredoc; without `-i` the script silently does nothing.) What to look for:

| Span | Tells you |
|---|---|
| `orchestrator.route` | `act` or `chat` (the fast conversational path) |
| `router.resolve` | which plugin, device and **executor** was chosen: `device_executor` for a plugin installed on a device, `server_executor` only for built-ins |
| `task.scheduler_call` / `executor.*` | the raw result; a plugin failing shows its `error` here |
| `dag.execute` | `completed / failed / skipped` counts |

A step "completed" in a few milliseconds when it should take seconds means nothing really ran: check `executor_id` and
the `output`/`error` of `task.scheduler_call`.

### Asking "why did it fail?" (causal analysis)

```bash
# admin token: the graph (nodes, edges with evidence level) and a deterministic diagnosis; no model call
curl -s -H "Authorization: Bearer $ADMIN" "$PAI/system/traces/<trace_id>/graph"    | jq '.failures, .truncated'
curl -s -H "Authorization: Bearer $ADMIN" "$PAI/system/traces/<trace_id>/diagnose" | jq '{confidence, summary, cause: .root_cause.code, evidence}'
```
`confidence` is `high | medium | low | unknown`; `unknown` and `low` have no `root_cause` (the record does not explain it).
In the admin Traces view a failed trace has a **Why did this fail?** button. The owner types `/why` (the latest failed request
of THEIR account) or `/why <request id>`; someone else's request id answers "I can't find that request."

## 9. Before you rely on a result

- `.venv/bin/python -m pytest tests device/tests -q` is the unit suite; these API recipes are for the running stack.
- The backend and the `pai-device` container reload on source changes (compose.dev); a Dockerfile change needs
  `docker compose -f compose.dev.yaml build <service>` then `up -d --no-deps <service>`. Recreating `pai-device` keeps its
  volume (device id, plugins, browsers).
- Tear down what you create: close channels, cancel transfers, delete watches, remove test files.
