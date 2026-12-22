<!-- Moved from docs/channels-design.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# Channels: live streams from a device (long-form design)

| Field | Value |
|---|---|
| Document ID | PAI-COM-009 |
| Module | [04 Communication](../04_communication/README.md) |
| Design status | Approved as designed |
| Implementation status | Implemented and Verified for `log.tail`: see [channels_log_tail.md](channels_log_tail.md). NOTE: the first line of the original below says 'proposal, nothing implemented'; that predates the implementation (tests/channels pass) |
| Moved | 2026-12-11 from `docs/channels-design.md` |

---

# Channels: live streams from a device (design)

Status: **implemented for `log.tail`** (see [channels_log_tail.md](channels_log_tail.md); this text is the original proposal). Words like "decided" or "chosen" mean chosen for implementation, not built. First kind: `log.tail`. Branch base: `voice-enabled-features`.
Work items are in [`channels_todo.md`](channels_todo.md).

## 1. Why

"I started a job on my server. Show me what it is printing right now." Today PAI can do two nearby things:

| Existing piece | What it does | Why it is not enough |
|---|---|---|
| **Watch** (`src/pai/watch/`, `device/.../watch/`) | The device checks a process and a log locally and sends a *sample* every interval; the server keeps the latest and pushes finished / failed / stuck. | Only counters, progress values and the one matched line leave the device. It is "report on a timer", not "send the lines to whoever is looking". |
| **Transfer** (`src/pai/transfer/`) | Moves one finished file device -> server -> device, checksummed and resumable. | One file with a known size and a final sha256. A log never ends. |

A **channel** is the missing third thing: a live, subscriber-driven flow of data from a device to the user's client.

## 2. Decisions taken (from the design discussion)

1. Channels are a **separate family** from transfers. We do **not** stretch `TransferService` to cover streams.
2. **Log tail only** in the first version. Process status as a live stream (`process.status`) is a later kind.
3. Data goes **through the server** over WebSocket (relay). Direct device-to-device is not a goal now.
4. The data transport is an **interface** and the protocol reserves a signalling slot, so media (WebRTC) can come later
   without changing the control plane. Live video and screen sharing are **out of scope** (section 11).
5. Consumer first: the **Flutter app**. A **web log viewer is a separate follow-up** (own PR, after the app); the
   subscriber endpoint is plain WebSocket with one-time-ticket auth, so a browser can use it unchanged (section 5).
6. **Two gates for consent**: an explicit start in the app for every session, **and** a per-device switch
   `allow_log_streaming` (off by default) on the machine being read (section 9, item 3).
7. **Redaction is layered and additive**: built-in defaults + per-device patterns (Files plugin settings) +
   optional extra patterns per channel. A client can never remove a built-in or per-device pattern (section 9, item 5).
8. **Only a person can start a channel**, from the Devices screen or a watch card (or the API with their own
   credentials); chat can at most *propose* one with an Open card (later). See 4.3.
9. **Views are declarative and bounded** (a fixed operator list, no user code); they run in the app by default, with
   opt-in device pushdown, and the model may only write a view spec that the user opens with a tap (section 4.4).
10. **The model may analyze channel data only on demand** (level 1): user-started, scoped to a window, tools disabled,
   behind a third device switch `allow_log_analysis`. Triggered analysis (level 2) is later; continuous analysis is not
   planned (section 4.5).
11. **Channels live in memory** (a server restart ends them; the app offers a one-tap "start again"). The persisted
   alternative is documented in 7.1 but **not implemented**.

**v1 scope: one reliable workflow.** Open PAI, select a remote Linux device, select an allowed log file, explicitly start
streaming, see live logs, pause, reconnect or stop. If that is reliable, secure and memory-bounded, everything else
(snapshot, watch link, views, analysis, plugin streams, web) builds on it. Anything that does not serve that workflow
waits for its own PR (see the PR plan in the TODO).

Defaults assumed where the discussion did not settle a point (easy to change): one source device can have several
subscribers (fan-out is natural); a new subscriber first gets the last 200 lines, then live.

## 3. Non-goals

* No video, audio or screen sharing (needs WebRTC, a different transport and OS capture permissions).
* No user scripts and no write-back (views are declarative and read-only; section 4.4).
* No log search, storage or history. The server keeps a bounded in-memory ring buffer for catch-up and reconnect only.
* No commands are run. A channel only reads a file that the user's Files plugin allows.
* No agent access. `channel.*` is never an agent tool (like `watch.*` and `transfer.*`; see `agent.tools.DENY_PREFIXES`).
* Not a replacement for watches: alerts when a job ends or fails stay with the watcher.
* **Not a message broker (Kafka, NATS, a queue) and not built on one.** A channel is a *session with consent, demand
  and policy*: the subscriber starts the flow, the device reads only while someone listens, lines are never stored,
  and the device applies path rules, redaction and rate limits before anything leaves it. A broker is a transport and
  durable storage layer: it gives none of that, and persisting logs that may print secrets is the opposite of what we
  want. The one place a broker could fit later is **under** the transport interface: the project's event bus already
  has an optional NATS transport, which could carry `channel.data` frames between several backend instances. That is a
  scaling concern, not a first step.
* **Not a live shell.** A shell needs input as well as output, and `shell.exec` is high risk with per-command approval
  (whitelist, asked every time or once per session for that exact command, never "always"). An interactive terminal
  would bypass that, and a command filter in front of a PTY cannot be made reliable. What fits those rules is a
  *command runner*: pick a plugin capability, fill its parameters, approve it, and its output streams back (see 10.1,
  `capability.stream`). A real `shell.session` kind is not planned; it would need its own design and risk class.

## 4. Vocabulary

* **Channel**: one live flow of one *kind* from one *source device*, identified by `chn_<16 hex>`.
* **Kind**: what flows and how it is read. `log.tail` first. A kind owns its parameters, its source reader, its
  safety rules and its backlog policy.
* **Source**: the device that produces the data (`pai-device` on Linux / server first).
* **Subscriber**: a client (the app) that receives the data. A channel runs only while it has at least one.
* **Ring buffer**: the last N items per channel, in server memory, numbered by a monotonic `seq`.
* **Transport**: how frames travel (`ws-relay` now; `webrtc` reserved).

### 4.1 Sources and sinks: the model in one place

1. **Source: something that produces data on a device.** It is code on the device, implemented by a *kind*
   (`log.tail`: a bounded file reader). It is created when the device is told to open a channel: the device re-checks
   its rules, starts the kind's reader with the channel's parameters, and stops it when the channel closes. A source
   never exists on its own, and nothing creates one separately.
2. **Sink: something that consumes data.** It is a **subscriber**: the app's log window, later a web page. It is
   created when a client attaches to the channel's WebSocket (with a ticket). The sink's code is the client screen
   that renders that kind. A sink produces nothing; it can leave and come back with `from_seq`, and has its own
   bounded queue.
3. **Channel: the session that connects one source to its sinks.** A user creates it with
   `POST /channels {kind, device, params, sink_supports}`. The server checks ownership, remote-access, the device
   supports the kind, `allow_log_streaming`, the Files plugin and path, the limits, and that a sink can render the
   kind; then it records the channel and waits for the first subscriber, which makes it open the source. The channel
   holds no knowledge of what the data means: it numbers items, keeps the ring buffer, routes frames and enforces
   limits and consent.
4. **How each side knows what the data is: the kind is the contract**, written down as a *kind descriptor* (4.2).
   The device says which kinds it can **produce**; each client says which kinds it can **display**; the channel
   carries the descriptor in its `hello` frame so a sink picks the renderer for that exact kind and version.

Where it applies:

| Situation | Kind | Status |
|---|---|---|
| Watch a training run or a build print its output | `log.tail` | first kind |
| See what a crashed job printed last | `log.tail`, snapshot mode (8.1) | first kind |
| Your own script reports progress | `log.tail` on the log file it writes (an allowed folder) | first kind, no new code |
| Live status of a running program (step, loss, CPU) | `process.status` (the existing watch samples) | later |
| Output of a plugin action that runs for a while; a sensor or camera preview from a plugin | `capability.stream` (10.1) | later |
| Screen sharing, live video | media channel over WebRTC (section 11) | much later |
| An interactive shell | not planned (section 3) | no |
| Moving one finished file | a transfer, not a channel | separate family |

### 4.2 Kind descriptor and sink capabilities

Every kind is described once, in a small versioned descriptor that both the server and the clients know:

```json
{"name": "log.tail", "version": 1,
 "content_type": "text/line",
 "params_schema": {"path": "string, absolute", "backlog_lines": "int 0..1000", "follow": "bool", ...},
 "item_schema": {"text": "string, max 4096 bytes", "ts": "number, epoch seconds"},
 "delivery": "live",
 "transport": "ws-relay",
 "requires": {"source_plugin": "files", "device_switch": "allow_log_streaming"}}
```

* The descriptor is the contract. A change to the item shape or the params is a **new version** (`log.tail/2`); old
  and new may exist side by side.
* **Producers:** a device reports the kinds it can produce, versioned: `"channels": ["log.tail/1"]` (in its
  `connected` frame / capability report). Creating a channel on a device that lacks the kind fails with a plain
  message ("that device's agent does not support log tail yet; update it").
* **Displayers (sink capabilities):** a client lists what it can render in `sink_supports: ["log.tail/1"]` when it
  creates a channel (the app has a renderer registry keyed by `name/version`). If no listed kind matches, creation
  fails with 409 ("no screen in this app can show that kind of stream; update the app") instead of failing silently
  on the client.
* **At attach:** the `hello` frame carries the descriptor. A sink that meets an unknown kind or a newer version shows
  that message and detaches; it never guesses. Items that do not match the item schema are dropped and counted, never
  rendered.
* The server validates params against `params_schema` and trusts nothing from the device: device frames are checked
  against `item_schema` and size limits before they enter the ring buffer.

### 4.3 How a channel is requested

**Only a person, through an explicit action in the app, can start a channel** (consent Gate A, section 9). Every
route below ends in the same call, `POST /channels`, and faces the same checks.

| Route | What the user does | Status |
|---|---|---|
| **Devices screen** (main) | Open a device, tap **Live log**, pick a file (the Files plugin's allowed folders, or a typed path), choose **Follow** or **Last N lines**, optionally add extra redaction patterns, press Start. | first version |
| **Watch card** | **Show log** on a watch opens a snapshot (finished or failed watch) or a live view (running watch) on the watch's own log path. | first version |
| **API** | `POST /channels` with the same body, authenticated like any call. Not a way around the gates: the device switch, the Files plugin and the path rules still apply. | first version |
| **Chat proposal card** | The user asks "show me the training log on my server"; PAI replies with a card ("Live log of /home/me/train.log on <server>. [Open]"). Tapping **Open** is the explicit start. Chat only **proposes**; it never starts a channel. Only when the file is already known (for example from a watch). | later |
| **`/tail` slash command** | A client-side command that opens the start screen with the fields prefilled. It calls no model. | later |

What happens on Start:

1. The app sends `POST /channels {kind, device, params, sink_supports}`.
2. The server checks, in order: the device is the user's (else "not found"), the remote-use switch, the device is
   online, it supports the kind, `allow_log_streaming` is on, the Files plugin is installed and the path is allowed,
   the limits, and that a sink can display the kind (4.2). The first failure ends the request with a message that
   names the missing piece, for example "log streaming is turned off on <device>; turn it on in that device's
   settings".
3. On success the app receives the channel id, asks for a ticket, attaches, and the first subscriber makes the server
   open the source on the device (4.1).

What can **not** start a channel: a plan produced by the planner, a schedule, an agent, a watch by itself, or any
background job. `channel.*` is never an agent tool and is not offered to the planner as a capability (add it to
`agent.tools.DENY_PREFIXES` and keep it out of the capability router's plan vocabulary). The reason: starting one
means choosing a file whose contents will leave the device, which needs a person looking at the device and path, and
chat text can reach the model. The chat proposal card keeps that rule intact: the card is data, and the tap is the
user's action.

### 4.4 Views: manipulating a stream live

A sink does more than display. A **view** applies a short pipeline of operators to a channel's items and shows the
result live: filter and search, extract named values from lines, compute over a window, render a chart or a table.
Editing the pipeline changes the picture immediately.

**What a view is not:** it is not code (no user scripts), and it does not write back to the source. Controlling the
source (changing a setting, sending input) is two-way and is a different design (the command runner, section 3).

**A view is a declarative spec**, validated against a schema:

```json
{"channel": "chn_ab12",
 "ops": [{"op": "filter", "regex": "ERROR|WARN"},
         {"op": "extract", "pattern": "step (?P<step>\\d+).*loss=(?P<loss>[\\d.]+)"},
         {"op": "window", "field": "loss", "fn": "avg", "size": 50, "as": "loss_avg"},
         {"op": "chart", "x": "step", "y": ["loss", "loss_avg"]}]}
```

* **Operators (a fixed list):** `filter`, `extract`, `map`, `window` (`avg`, `min`, `max`, `sum`, `count`, `rate`),
  `downsample`, `chart`, `table`. New operators are added to the schema, never evaluated from free text.
* **Typed by content type.** Each operator takes one content type and gives another (kind descriptor, 4.2):
  `filter`: `text/line` -> `text/line`; `extract`: `text/line` -> `record/fields`; `window`: `record/fields` ->
  `record/fields`; `chart` / `table`: `record/fields` -> a rendering. The app's renderer registry picks the widget by
  the final content type, and a pipeline that does not type-check is rejected before it runs.
* **Bounds:** patterns obey the watch pattern rules (count, length, no nested quantifiers); at most 8 operators per
  view; a CPU budget per item and per view; a cap on the output rows kept for a chart (older points are downsampled).

**Where a view runs: three tiers**

| Tier | Where | Good for | Trade-off |
|---|---|---|---|
| **A. Client** (default, built first) | in the app, over the items it received (its local buffer plus new items) | search, filter, highlight, extract, window math, charts | Instant when the expression changes. Nothing new leaves the device. Limited to the client's buffer. |
| **B. Device pushdown** (opt-in) | on the device, before items are sent | "only ERROR lines", "only the numbers" | Less data and bandwidth, and *less exposure* (numbers instead of raw lines). Filtered-out lines cannot be recovered later, and an edit takes a round trip. |
| **C. Server derived channel** (later) | a view shared by several subscribers, or aggregates beyond one client's buffer | shared dashboards | Needs a derived-channel concept and server CPU budgets. Not planned now. |

Default: the device sends the raw lines (already redacted and limited) and the client computes. Pushdown is chosen
per channel and is the privacy-friendly option for "I only want the loss curve".

**Pushdown protocol (tier B).** A new server -> device frame changes the running source without reopening it:

```json
{"type": "channel.update", "channel_id": "chn_...", "patch": {"filter": {"regex": "ERROR|WARN"}, "extract": {"pattern": "..."}}}
```

Only the fields the kind lists as updatable (`filter`, `extract`, `backlog_lines`) can change; never `path`, never
redaction, never limits. The device re-validates every pattern with the same bounds, applies it from the next batch,
and answers with a `channel.event {kind: "updated"}` (or a plain-words refusal). The server trusts nothing from the
device and nothing from the client's spec.

**Safety rules for views**
1. Redaction runs on the device **before** any view, so a view can never un-redact or reveal a line the channel would
   not have sent.
2. A view only sees data the user could already see in that channel; it adds no source, no path and no permission.
3. Operators are data: bounded regex, bounded windows, no code, no network, no files. Cost is budgeted per item and per
   view; a view that exceeds its budget is stopped with a plain message, not left to stall the app.
4. View output is untrusted data like the channel itself: never in a prompt and never in memory, except through the
   on-demand analysis of 4.5 (user-started, tools disabled, `allow_log_analysis`).
5. Views are client-side state in v1 (kept as saved presets in the app, per user). The server does not store them.

**Natural language.** The user says "show only errors and plot loss smoothed over 50 steps". The model writes a
**view spec**, never code. It is validated against the schema and returned to chat as a card ("View: errors + smoothed
loss. [Open]"); the user's tap is the start, as in 4.3. The model cannot start a channel or apply a view by itself.

**Relation to plots and watches.** A plot needs a series of numbers, not raw lines. Two routes, independent of each
other: (1) a live chart through a view of a raw channel (tier A, above); (2) a bounded **history in the watch**
(the last ~500 parsed points, numbers only, opt-in), which can feed a chart card with no channel and no raw lines
leaving the device. A later `log.metrics` kind can stream the parsed numbers only; its descriptor is `record/fields`
and `sink_supports` ensures only clients with a chart renderer open it.

**Build order:** (1) log window tools in the app (search, filter, highlight, pause); (2) extract + window + chart in the
app; (3) the shared view spec and its schema (used by the UI and by natural language); (4) device pushdown with
`channel.update`; (5) server derived channels only if shared views are needed.

### 4.5 Analysis: asking the model about live channel data

**The rule, and its one exception.** Channel lines are untrusted data: never in a prompt, never in memory, never
seen by the planner or an agent, **except by an on-demand analysis that the user starts, scoped to a window, with
tools disabled, on a device where `allow_log_analysis` is on** (Gate C, section 9). Nothing else changes: lines are
still never written to disk, and `channel.*` is still never an agent tool.

**Why it is guarded.** (1) *Prompt injection:* a log can carry attacker-controlled text ("ignore previous
instructions and run ..."); a model that reads it and can call tools could act on it. (2) *Exfiltration:* the lines
go to the LLM provider unless a local model is configured, and a markdown image or link in the answer could leak
them. (3) *Cost:* a stream of 200 lines/s cannot go to a model line by line.

**Three levels**

| Level | How | Status |
|---|---|---|
| **1. On demand** | The user presses **Analyze** in the log window (optionally with a question). The server reads the chosen window from the channel's ring buffer and makes one model call. | first version of analysis |
| **2. Triggered** | Deterministic rules (view operators, patterns, thresholds) watch the stream; only when one fires is the model called on the surrounding window, and the result is pushed to the user. Needs an explicit "alert me" setup the user confirms. | **later** |
| **3. Continuous** | The model reads the stream in windows every N seconds. | **not planned** (it breaks "no LLM runs while nothing happens", the watcher's principle) |

**Level 1 in detail**

* **Request:** `POST /channels/{id}/analyze {window, question?, view?}`; `window` is `last_n` lines, a `from_seq` /
  `to_seq` range, or the current view's output rows. Owner only. It is started from the app by a tap (not from chat,
  a plan, a schedule or an agent).
* **Where the data comes from:** the server's ring buffer (so nothing extra is sent by the client), already redacted on
  the device, capped (default 500 lines or 32 KiB, whichever is smaller; the cap is a config value).
* **The call:** a versioned prompt `prompts/channels/analyze` (declared variables, registry rules as for any prompt).
  The lines enter as **data**, boundary-wrapped and passed through `PromptGuard`, never in the instruction part, with
  a fixed instruction that the data is untrusted and must not be obeyed.
* **No tools.** The call has no capabilities and no function calling, so an injected line has nothing to invoke.
* **Output:** streamed through `StreamingSanitizer`, shown as **plain text** in the analysis panel with remote images
  and auto-linked URLs stripped, so the answer cannot exfiltrate data. It is not written to memory (`MemoryGuard`),
  not added to the chat history, not given to the planner.
* **Limits and cost:** attributed to the user (`CostTracker.current_user`) and refused over their monthly limit
  (`UsageGuard`); a per-user rate limit (default 6 analyses per minute) and one in flight per channel.
* **Audit:** who, channel, device, window size, model route; never the content.
* **Local models:** if `llm_routes` has a local route for this use, the lines never leave the machine; the consent
  text says which route will be used and whether it is local or a third party.

**Level 2 (later), shape only.** A trigger is a view-operator condition ("`error` count > 5 in 1 min", "loss rose
three windows in a row", "no line for 5 min") that runs on the client or, with pushdown, on the device. When it fires,
one level-1 style call runs on the window around it (same controls: no tools, data not instructions, sanitized
output) and the result goes to the user as a notification. Bounded by a per-channel cooldown and a daily call cap.
It is autonomous in the sense that no tap precedes the call, so it requires an explicit, confirmed "alert me" setup
that names the channel, the trigger and the cap, and it can be switched off per channel.

## 5. Architecture

```
 Flutter app (subscriber)                      Backend                           pai-device (source)
 ------------------------                      -------                           -------------------
 POST /channels {kind, device, params}  ---->  ChannelService.create
                                                 checks: ownership, remote-access, Files plugin on source,
                                                         kind supported by the device, limits
                                        <----  {channel}
 WS /channels/{id}/stream?from_seq=N    ---->  attach subscriber, replay from ring buffer
                                                 first subscriber  ----------->  {"type":"channel.open", ...}
                                                                                  ChannelRunner -> kind reader
                                                 ring buffer  <----------------  {"type":"channel.data", seq, lines}
                                        <----  frames (data / state / gap / closed)
 last subscriber leaves (+30 s grace)           ----------->  {"type":"channel.close", ...}   (device stops reading)
```

Layers (each replaceable on its own):

1. **Control plane (generic, no knowledge of logs).** `ChannelService`: records, state machine, ownership,
   limits, subscriber tracking, ring buffer, audit, state pushes. Same for every future kind.
2. **Kind.** Described by a versioned descriptor (4.2). Server side: `ChannelKind` (validate params, authorize, limits, backlog policy). Device side: the
   reader that turns the source into items. Mirrored in Dart only for the subscriber (rendering).
3. **Transport.** `ws-relay`: JSON frames over the existing device WebSocket (device -> server) and a
   per-channel subscriber WebSocket (server -> app). The interface is `Transport.open_source(...)` /
   `Transport.attach_subscriber(...)`; a `webrtc` transport would add a signalling exchange (section 11).

### Subscriber authentication: a one-time ticket, not the login token in the URL

Other WebSockets here pass the login token as `?token=` (`WS /agents/{id}/ws`). A URL ends up in proxy and access
logs, and a channel carries sensitive lines, so `WS /channels/{id}/stream` does **not** take the long-lived JWT.
The client calls `POST /channels/{id}/ticket` (normal bearer auth, owner only) and gets a single-use ticket valid for
60 s, bound to that channel and user; the WebSocket URL carries `?ticket=...`. An unused or reused ticket is
rejected. The app and a future web page use the same flow, and ownership is re-checked on connect.

### Why a dedicated subscriber WebSocket

Transfer progress is pushed on the shared device WebSocket because it is tiny and rare. Log lines are neither.
`WS /channels/{id}/stream` keeps high-volume data off the shared socket, gives each subscriber its own
back-pressure and its own `from_seq` resume, and works unchanged for a browser. The shared device WebSocket still
carries **state changes only** (`channel.state`: opening, live, source_lost, closed), the same way as
`transfer.progress`, so the Channels screen stays live without opening a data socket.

## 6. Protocol

Versioned by kind descriptor (4.2): a device lists the kinds it can produce, e.g. `"channels": ["log.tail/1"]`, in
its `connected` frame / capability report; a client lists what it can display in `sink_supports`. A mismatch fails
with a plain message on either side, never silently.

### Server -> device

```json
{"type": "channel.open", "channel_id": "chn_...", "kind": "log.tail",
 "params": {"path": "/home/me/train.log", "backlog_lines": 200, "strip_ansi": true, "redact_extra": ["..."]},
 "lease_s": 45, "limits": {"max_line_bytes": 4096, "max_lines_per_s": 200, "max_bytes_per_s": 262144, "batch_ms": 200},
 "from_seq": 0}
{"type": "channel.close", "channel_id": "chn_...", "reason": "no_subscribers|user_closed|expired|server_stopping"}
{"type": "channel.update", "channel_id": "chn_...", "patch": {"filter": {...}, "extract": {...}}}   // pushdown, see 4.4
{"type": "channel.keepalive", "channel_id": "chn_..."}   // renews the source lease, see section 7
```

### Device -> server

```json
{"type": "channel.data", "channel_id": "chn_...", "batch": 17,
 "items": [{"text": "step 4200 loss 1.83", "ts": 1765012345.12}], "dropped": 0}
{"type": "channel.event", "channel_id": "chn_...", "kind": "rotated|truncated|file_missing|source_error",
 "detail": "plain words"}
```

The device sends only a per-channel `batch` counter (starting at 1, strictly increasing). The server rejects a
batch that is out of order or repeated, and assigns the sequence numbers itself when it appends to the ring buffer;
it never trusts sequence numbers or sizes from the device. `dropped` is how many items the device discarded in this batch to respect its rate limits.

### Additions made while building the device side

- `channel.data` may carry `"final": true` (strict bool, default false): the last batch of a snapshot.
- `channel.open` may carry `requested_by_device` so the device can apply its own remote-use switch.
- The backend tells each device its switches with `device_switches` in `connected` and later `device.switches` frames; until then `allow_log_streaming` is off (fail closed).
- `agent_ready` carries `"channels": ["log.tail/1"]`.
- A refusal is a first `channel.event` of kind `source_error` with plain words; no `channel.data` follows.
- `channel.update` accepts only the fields the kind lists (`backlog_lines`); a refused change is answered with an `updated` event and never kills the channel.
- The server ignores a `batch` that repeats, goes backwards, or jumps more than 10,000 ahead (a leap would lock out every honest batch after it). A re-open resets the counter: a new reader on the device counts from 1.
- `source_error` on a live channel ends it (`live -> closed`, reason `source_error`, trigger `source_ended`) with the device's own words as the message.
- `POST /channels` refuses in this order: not found, remote use, offline, kind support, Gate B (`PUT /devices/{id}/log-streaming`, owner only, audited), Files plugin, limits.

- Failure context (8.2) as built: the owner switches it on for a running watch in the app (`PUT /watches/{id}/failure-context`, audited), not through `watch.create`; the server keeps the lines in the watch's JSON `flags` (no migration) and returns them only at `GET /watches/{id}/failure-context`, never in a view, summary, notification or capability result. The device refuses (with a short reason instead of lines) when the Files plugin is missing, the folder is not allowed or a redaction pattern is bad.

### Server -> subscriber (`WS /channels/{id}/stream?from_seq=N`)

```json
{"type": "hello", "channel": {...}, "kind": {"name": "log.tail", "version": 1, "...": "descriptor, 4.2"}, "oldest_seq": 842, "latest_seq": 1042}
{"type": "data", "first_seq": 1043, "items": [{"text": "...", "ts": 1765012345.3}], "dropped": 0}
{"type": "gap", "from_seq": 700, "to_seq": 841}          // N asked for is older than the ring buffer
{"type": "event", "kind": "rotated", "detail": "..."}
{"type": "state", "state": "source_lost", "detail": "the device went offline"}
{"type": "closed", "reason": "...", "message": "plain words"}
```

**Sequence semantics (precise).**
* Numbering is **per item**, not per batch: a `data` frame carries `first_seq`, and item *i* of the frame has sequence
  `first_seq + i`. Sequences start at 1 per channel and increase by 1 with no holes inside the ring buffer.
* `from_seq` on attach is **inclusive**: the first sequence the client wants. A client that has seen up to `N`
  reconnects with `from_seq = N + 1`; `from_seq = 0` means "the backlog, then live".
* `hello` gives `oldest_seq` and `latest_seq` (both inclusive, `oldest_seq` is the first still in the ring buffer).
  If `from_seq < oldest_seq`, a `gap {from_seq, to_seq}` frame (both inclusive: exactly the missed sequences)
  precedes the replay. `from_seq > latest_seq + 1` is an error.
* Order is guaranteed **per channel and per subscriber**. A client ignores any frame whose items are all `<=` the last
  sequence it has seen (duplicates after a reconnect).
* Device-side drops are not gaps: they are reported in `dropped` on the batch they happened in.

**Taxonomy.** States: `requested`, `opening`, `live`, `source_lost`, `closed`, `failed`. `channel.event` kinds:
`rotated`, `truncated`, `file_missing`, `source_error`, `updated`. `closed` reasons: `no_subscribers`, `user_closed`,
`expired`, `server_stopping`, `server_restarted`, `streaming_disabled`, `snapshot_done`, `too_slow`, `lease_expired`,
`source_error`. Every one has a plain-words message for the user.

A subscriber that cannot keep up is not allowed to stall the channel: each subscriber has a bounded send queue;
on overflow the oldest queued frames are replaced by one `gap` frame (drop-oldest), and the counter is reported. A
subscriber that overflows repeatedly (default: 5 times within 30 s) is disconnected with `closed: too_slow`, so one
stuck client cannot cost the server memory and CPU indefinitely.

## 7. Session model

State machine (server):

```
requested -> opening -> live <-> source_lost -> closed
                |                                  ^
                +------ failed ---------------------+
```

**Transitions (all others are invalid and rejected, and tested):**

| From | Event | To |
|---|---|---|
| `requested` | first subscriber attaches | `opening` |
| `requested` | no subscriber within 60 s, or `DELETE` | `closed` (`expired` / `user_closed`) |
| `opening` | device's first frame or event | `live` |
| `opening` | device refuses (`failed` reason) or no answer in 10 s | `failed` |
| `live` | device disconnects or lease cannot be renewed | `source_lost` |
| `live` | last subscriber leaves, and 30 s pass without one | `closed` (`no_subscribers`) |
| any non-terminal state | `DELETE`, lifetime, switch off, server stopping | `closed` (matching reason); a channel stuck in `opening` or `source_lost` must always be closable |
| `source_lost` | device returns within `source_grace_s` | `opening` (re-open from latest) |
| `source_lost` | grace expires | `closed` (`source_error`) |
| `failed` | (terminal) | `closed` after the message is delivered |

**Ownership.** `ChannelService` owns the lifecycle and every transition (one per-channel lock serialises them); the
device's `ChannelRunner` owns only the local reader task, and stops it on `channel.close`, on a lost WebSocket, or when
its lease lapses. **Source creation is atomic:** `requested -> opening` happens exactly once, by the first attach under
that lock; concurrent attaches simply join the same channel and wait for `live`, so two readers can never be started
for one channel. A re-open after `source_lost` is the same single transition.

**Source lease (device stops reading if the backend dies).** `channel.open` carries `lease_s` (default 45). The server
sends `channel.keepalive` every `lease_s / 3`; any server frame for that channel also renews it. If the device sees
neither for `lease_s`, or its WebSocket drops, it stops the reader and drops the channel locally (it does not wait for
a `channel.close` that will never come). A backend crash therefore leaves no device reading a file for nobody.

* `requested`: created, waiting for the first subscriber to attach (an unattached channel expires after 60 s).
* `opening`: `channel.open` sent, waiting for the device's first frame or event.
* `live`: data flowing. `source_lost`: the device disconnected; the channel waits `source_grace_s` (30 s) and, if
  the device returns, re-sends `channel.open` with `from_seq` = latest, otherwise closes.
* `closed`: reason recorded (a snapshot ends with `snapshot_done`). `failed`: the device refused (plain reason, e.g. "needs the Files plugin").
* The device reads only while the channel is open. After the last subscriber leaves, the server waits 30 s
  (reconnect grace), then sends `channel.close`.
* Channels are in memory only (decision, see 7.1). On server restart every channel is gone; the app is told and
  offers "start again".

**Independent timers** (a lost source and an empty audience are different conditions with different clocks):

| Timer | Default | Meaning |
|---|---|---|
| unattached expiry | 60 s | `requested` with no first subscriber |
| open timeout | 10 s | `opening` with no answer from the device |
| subscriber grace | 30 s | no subscribers left: wait for a quick reconnect, then close the source |
| source grace (`source_grace_s`) | 30 s | device disconnected: wait for it to return, then close |
| source lease (`lease_s`) | 45 s | device stops reading when it hears nothing from the server |
| ticket lifetime | 60 s | one-time subscriber ticket |
| max lifetime | 12 h | channel total, renewable by the user |

Limits (initial values, configurable under `channels:` in `config.yaml`; **they are starting points: a benchmark with a
realistic producer (phase 4) must confirm or change them before they are treated as final**):

| Limit | Default |
|---|---|
| active channels per user | 3 |
| subscribers per channel | 3 |
| max channel lifetime | 12 h (renewable by the user) |
| ring buffer | last 1000 items or 512 KiB per channel, whichever is smaller |
| device rate | 200 lines/s, 256 KiB/s, 4 KiB per line (longer lines are truncated with a marker) |
| batch window | 200 ms (several lines per frame) |
| subscriber queue | 256 frames |

**Three different backlogs (not to be confused):**

| Backlog | What it is | Bound |
|---|---|---|
| *Initial read* | what the device reads from the end of the file when a channel opens | `backlog_lines` (default 200, max 1000), within a 64 KiB read (256 KiB for a snapshot) |
| *Ring buffer* | what the server keeps for catch-up and reconnect | last 1000 items or 512 KiB, whichever is smaller |
| *Replay on attach* | what a (re)connecting subscriber receives from the ring buffer | from its `from_seq` (or the last `backlog_lines` for a new one), never more than the ring holds; older is a `gap` |

### 7.1 Persistence: two options (only A will be implemented)

The ring buffer is in memory by design under both options: log lines are never written to disk (section 9). The
only thing that could be persisted is the **channel record** (device, path, options), never the lines.

* **Option A, in memory (decided; the one to build).** Nothing is stored. A server restart ends every channel; each
  subscriber receives `closed: server_restarted` and the app shows "stream ended (server restarted)" with a
  **Start again** button that re-creates the channel with the same parameters. Because the log file is the durable
  record, the backlog read on re-open brings the recent lines back, so the loss is only the short live catch-up.
  No table, no migration, no stored paths.
* **Option B, persisted record (documented, NOT implemented).** The record is saved (new `channels` table, migration)
  and, after a restart, the app could resume it automatically. It would need: which channels resume (only those with
  a subscriber still connected), a rule that nothing is read while nobody is subscribed (no auto-resume with no one
  watching), expiry of stale records, and a decision on whether stored paths are sensitive. It is the right choice
  only if restarts during long jobs turn out to be common. Switching later does not change the wire protocol: it adds
  a store behind `ChannelService`, so the code keeps the service free of storage details (a small `ChannelStore`
  protocol with an in-memory implementation now makes B a drop-in).

## 8. The `log.tail` kind

**Params**: `path` (absolute, required), `backlog_lines` (0 to 1000, default 200), `follow` (default true; `false` =
snapshot, see 8.1), `strip_ansi` (default true), `redact_extra` (optional extra regexes **added** to the built-in
and per-device ones, bounded count and length, no nested quantifiers, same checks as watch patterns).

**Device reader** (`device/src/pai_device/channels/log_tail.py`, pure and bounded like `watch/checks.py`):

1. Resolve the path (symlinks followed), apply the path policy (section 9), open read-only.
2. Backlog: read at most **64 KiB** from the end (live mode) or **256 KiB** (snapshot mode, 8.1) and keep the last
   `backlog_lines` complete lines (never more than 1000).
3. Follow: poll `stat` every 250 ms (inotify is an optional later optimisation). Read new bytes in bounded
   slices, split on `\n`, hold an unfinished last line until its newline arrives or 1 s passes with the line over
   the cap.
4. Rotation and truncation are visible, not silent: a changed inode or a smaller size sends a `rotated` /
   `truncated` event and continues from the start of the new file. A missing file sends `file_missing` and retries
   for 30 s before reporting `source_error`.
5. Decode UTF-8 with `errors="replace"`; strip ANSI escape sequences when asked; truncate lines at the cap; apply
   redaction **on the device, before the line is sent**.
6. Rate limiting: when over the line or byte budget the device drops the *oldest unsent* lines of the window and
   reports the count in `dropped` (a tail is for "what is happening now", not for lossless capture).

**Backlog policy on the server**: ring buffer, drop-oldest; a new subscriber gets the last `backlog_lines` of it, or
resumes from its `from_seq`.

### 8.1 Snapshot mode (`follow: false`)

The device sends the backlog (the last `backlog_lines` lines, read as in step 2 above, with the larger 256 KiB read
bound because a snapshot is one request for a finished job, where a long traceback matters more than latency) and the channel closes with
reason `snapshot_done`. No follow loop, no polling, no grace timers: one bounded read. It is the right tool for a
**finished or dead job** ("show me the last 200 lines of that log"), and cheaper than a live session. The same
rules apply (Files plugin, allowed folders, remote-use switch, consent, redaction, audit); a snapshot counts as a
channel for the per-user limit only while it runs. If the file is missing the channel ends with `file_missing` and a
plain message.

### 8.2 Post-mortem: the job failed while nobody was subscribed

A channel never records anything while nobody listens (no subscriber = nothing is read, and the ring buffer ends
with the channel). A failure that happens in that window is still recoverable, in three layers:

1. **A watch recorded the failure** (set before or at job start). The device sees the process exit or an error line
   (`Traceback`, `CUDA out of memory`, ...); the server stores the final sample and pushes a notification;
   `watch.status` answers later with "failed", the matched line and the counters. No subscription is needed.
2. **The log file is the durable record.** Opening a channel afterwards (a snapshot, or live) reads the backlog from
   the end of the file, so the traceback is visible if the program wrote it there.
3. **Opt-in failure context in the watch report** (new, small change to `pai.watch`). With
   `context_on_failure: true` on the watch, when the device detects `error` or process exit it also captures the last
   `context_lines` (default 20, max 50) of the watched log, redacted and size-capped (4 KiB per line, 16 KiB total),
   and sends them once, with the final report. The server stores them with the watch sample for the **server-wide**
   `watch.failure_context_retention_hours` (default 48, then they are deleted; one value the admin controls, not
   per watch, so a user cannot extend how long lines are kept) and `watch.status` shows them. This **widens what leaves the device** (today
   only the one matched line does), so it is off by default, set per watch, shown in the watch's confirmation text,
   passes through the same path policy and redaction as a channel, and is never given to an LLM or to memory
   (untrusted data, like channel lines).

Not covered, and said plainly in the UI: no watch was set and the log rotated; the program writes only to a
terminal (no file to read); the exit code when the program does not log it (the watch knows the process exited, not
always how).

**App link**: a watch card gets a **Show log** action that opens a snapshot (finished or failed watch) or a live
channel (running watch) on the watch's own log path, so "I got the notification" leads straight to "let me see what
happened".

**App** (`frontend/lib/channels/`, `frontend/lib/ui/channels/`): a log viewer screen with follow/pause, an indicator
when lines were dropped or the file rotated, copy, a clear "stop" and a banner while the stream is live. Opened from
the Devices screen and from a watch card.

## 9. Security and privacy

A live tail is more sensitive than a watch: **every line leaves the device**, and programs print secrets.

1. **Files plugin required on the source device and only its allowed folders are readable.** Same rule as transfers
   (PR #38): plugin installed and enabled, no default-folder fallback, secret folders (`~/.ssh`, `~/.aws`, ...) and
   system folders (`/etc`, `/proc`, ...) never. Implemented as `channel_path_refusal`, sharing the path code with
   `transfer_refusal`. The server checks up front (409 naming the device), the device checks again.
2. **Remote use switch.** Opening a channel on a device from outside it needs that device's
   `allow_remote_invoke` (`remote_access_denial(..., kind="invoke")`). From the device itself it does not. The
   device re-checks.
3. **Two gates.**
   * **Gate A: explicit start.** The user starts every session in the app (an explicit action with the device and
     file shown). It is not startable from chat or a schedule, and not by an agent.
   * **Gate B: per-device switch `allow_log_streaming`, off by default**, controlled on the machine being read. It
     applies to every channel on that device, because the lines leave the device whoever asks (unlike the remote-use
     switch, being "from the device itself" does not exempt it). It is stored with the device's other switches,
     owner-only, audited, delivered to the device in the `connected` frame and in later updates (the device fails
     closed until told), and re-checked by the device before opening. Turning it off closes that device's open
     channels with reason `streaming_disabled`. Creating a channel while it is off returns 409: "log streaming is
     turned off on <device>; turn it on in that device's settings".
   * **Gate C: per-device switch `allow_log_analysis`, off by default.** Sending lines to a model is more than viewing
     them: they leave the machine for the LLM provider unless a local model route is configured. It follows the same
     rules as Gate B (owner-only, audited, delivered to the device, fail closed) and is checked by the server before
     every analysis; it requires Gate B. Turning it off stops analyses on that device's channels. Refusal: "log
     analysis is turned off on <device>; turn it on in that device's settings". Its settings text says plainly where
     the lines go (which model route, local or third party).
4. **Visible on the device.** `pai-device` logs "log tail of <path> started by <device>" and
   `GET /devices/{id}/channels` lists active channels, so a user can always see and stop what is being read.
5. **Redaction before leaving the device, in three additive layers.** (1) Built-in defaults: bearer tokens,
   `sk-...`, `password=`, `api_key=`, private-key blocks. (2) **Per-device patterns**: a `redactPatterns` setting of
   the Files plugin on that device, applied to every channel and to the watch failure context (8.2), enforced on the
   device so no client can switch it off. (3) Optional **per-channel extras** (`redact_extra`) for one session. The
   merged list only ever grows: a request can add patterns, never remove or weaken layers 1 and 2. All patterns pass
   the same bounds as watch patterns (count, length, no nested quantifiers). Redaction reduces accidents; it is not a
   guarantee (say so in the UI).
6. **Content handling.** Lines live only in the server's bounded in-memory ring buffer. They are never written to
   disk, never stored in memory (`MemoryGuard`), never seen by the planner or an agent, and never put in a prompt:
   they are untrusted data. The one exception is the user-started analysis of 4.5 (tools disabled, boundary-wrapped,
   sanitized output, `allow_log_analysis`). The audit log records open / close / who / which device and path, **not content**.
7. **Ownership.** Another user's channel is a plain "not found". Channel ids are `chn_<16 hex>`, never paths.
   The subscriber WebSocket authenticates like every other WebSocket and re-checks ownership on connect.
8. **Bounded everything.** Line, batch, rate, queue, ring and lifetime limits (section 7) apply on both ends; the
   server never trusts sequence numbers, batch contents or sizes from the device.
9. **Tickets.** A ticket is random (at least 128 bits), stored only as its hash, bound to one user, one channel and
   one subscriber slot, valid for 60 s, and **consumed atomically** (compare-and-delete under a lock, so two
   concurrent connections can never both use it). It never appears in logs, traces or error messages.
10. **No content outside the ring buffer.** Line content is never in audit entries, traces, metrics, exception
   messages, diagnostic output or crash reports; errors carry ids, counts and plain-words reasons only. A test feeds a
   marker line through every failure path and greps all outputs for it.

## 10. Code layout

```
src/pai/channels/
  models.py        Channel, ChannelState, frames (Pydantic)
  service.py       ChannelService (control plane): create/attach/detach/close, limits, state machine, audit
  ring.py          RingBuffer (bounded by items and bytes, seq numbers, gap detection)
  kinds/__init__.py  ChannelKind protocol + registry
  kinds/log_tail.py  server side of log.tail: validate params, path pre-checks, limits
  transport.py     Transport protocol + WsRelay
  README.md
src/pai/api/routes/channels.py     POST/GET/DELETE /channels, GET /devices/{id}/channels, WS /channels/{id}/stream
device/src/pai_device/channels/
  runner.py        ChannelRunner: handles channel.open/close, one task per channel, emits channel.data/event
  log_tail.py      the pure bounded reader
(also touched: src/pai/watch/models.py + service.py + store.py, device/.../watch/checks.py: opt-in failure context, 8.2)
frontend/lib/channels/             ChannelApi, ChannelSession (WebSocket, reconnect with from_seq), models
frontend/lib/ui/channels/          LogTailScreen, channel list on the device screen
design_docs/04_communication/channels_design.md, design_docs/04_communication/channels_todo.md
```

Wiring: `app_context.py` builds `ChannelService` next to `TransferService`; frames reach it through the same device
message dispatch that handles `watch.report` and the transfer frames. Config group `channels:` (limits above) must
match a field in `src/pai/config/` (`pai-validate-config`).

### Relation to transfers (no refactor yet)

Both need ownership, the remote-access gate, the Files plugin requirement, per-user limits, pushed state and a state
machine. We build channels with a small core of its own and **extract shared helpers only after both exist**
(a separate, later change; tracked in the TODO). The shared code will live in a new package **`pai.flows`**
("device-to-client flows: transfers and channels"): ownership, remote-access gate, plugin requirement, per-user
limits and state pushes. It is not named `pai.sessions` because `pai/session/` (AsyncSession management) already
exists, and not `pai.common`, which holds enums, constants and the base `Manager` and should not grow device logic. Doing it later keeps this work from destabilising transfers.

### 10.1 Relationship to plugin stream capabilities (`taskType: stream`)

A plugin capability can already be declared `taskType: stream` in its manifest ("emits frames until stopped";
`camera.stream` uses it, and `task.stream` events exist). It is a different mechanism from a channel:

| | Plugin stream task (exists) | Channel (this design) |
|---|---|---|
| Started by | a task run (chat, agent, orchestrator) | the user opening a subscription |
| Frames go to | the task event stream of a chat session | a per-channel subscriber WebSocket |
| Replay / resume | no (high-frequency frames are not recorded) | ring buffer, `from_seq`, `gap` frames |
| Produces while nobody listens | runs until stopped | no: the source runs only while subscribed |
| Approval | the normal per-capability path (risk, confirmation, audit) | explicit start + `allow_log_streaming` |

The two are not merged now. The extension point is a later kind, **`capability.stream`**: its source is a running
plugin `stream` capability, started through the **normal orchestrator path** (so authorization, risk and approval are
unchanged and `channel.*` still cannot be an agent tool), and the channel adds subscriptions, replay, back-pressure
and limits on top. Its descriptor takes `content_type` and `item_schema` from the capability's declared output.
That gives one answer to "how do sources get created": a built-in device kind (`log.tail`) or a plugin author's
`stream` capability. The kind interface (4.2) is shaped so this fits without changing the control plane.

### 10.2 Single backend instance (a v1 limitation)

Channel state (records, subscribers, the ring buffer, tickets) is **process-local memory**, as is the device connection
it depends on. v1 therefore supports **one backend instance**; the deploy docs say so. With several instances, a
channel created on instance A could not be served to a subscriber that reached instance B.

The way out, kept possible but not built: the instance that holds the device's WebSocket is the natural **owner** of
its channels; other instances proxy subscriber traffic to it, either by sticky routing on the channel id or by relaying
`channel.data` frames through the optional NATS transport of the event bus (`src/pai/event_bus/`). Ownership stays
central (one instance decides each channel's transitions) so two instances never both believe they own one channel. The
`Transport` interface and the `ChannelStore` protocol (7.1) are the seams for this. No broker is introduced in v1.

## 11. Future: media channels (video, screen sharing)

Not designed in detail here, only kept possible:

* Media needs **WebRTC**: the server does signalling only (offer / answer / ICE over the device WebSocket), media
  flows device to device or through a TURN relay; encoding (H.264 / VP8 / AV1), keyframes for late joiners, and
  dropping frames instead of queueing (latency over completeness).
* Needs per-platform capture behind the existing `screen` / `input` permissions (Linux portal, Android
  MediaProjection), a stronger consent model than a log tail (always-visible indicator, per-session approval),
  `aiortc` on pai-device, `flutter_webrtc` in the app and a STUN/TURN server in `deploy/`.
* What this design reserves now: the `Transport` interface, a `signal` frame type in the protocol, and a kind
  declaring `transport: "ws-relay" | "webrtc"`. Nothing else is built for it.

## 12. Observability and failure behaviour

* Tracing spans `channel.open`, `channel.attach`, `channel.close` (ids, kind, device; never content). Counters:
  active channels, frames, dropped items, gaps, subscriber overflows.
* Device offline mid-stream: subscribers get `state: source_lost`, then `closed` after the grace period.
* Subscriber offline: the channel keeps reading for the 30 s grace, then closes; a quick reconnect with `from_seq`
  loses nothing still in the ring buffer, otherwise a `gap` frame says exactly what was missed.
* Server restart: all channels end; the app shows "stream ended (server restarted)" with a restart button.
* The ring buffer is bounded and covered by a leak test (`tests/leaks`).

## 13. Testing

* `tests/channels/`: service (limits, state machine, grace timers with a fake clock), ring buffer (bounds, gaps),
  protocol frames, routes (ownership = not found, other user's subscriber rejected), and a **round trip** with the
  real device runner (like `tests/watch`).
* `device/tests/test_channels.py`: rotation, truncation, partial lines, long lines, binary garbage, ANSI, redaction,
  rate limiting, `file_missing`, the path policy (no Files plugin, no allowed folder, secrets, symlink out).
* Flutter: `ChannelSession` with a fake WebSocket (reconnect with `from_seq`, gap rendering), the log screen
  (follow / pause / dropped banner), the device-screen entry point.
* `tests/leaks`: a hot loop of lines keeps memory flat (wait for the event queue each step, as the other leak tests do).
* Security tests: every refusal in section 9 has a test that asserts the plain-words message.

## 14. Decisions and open questions

### Decided

1. **Consent:** two gates, the explicit start in the app plus the per-device `allow_log_streaming` switch, off by
   default (section 9, item 3).
2. **Redaction:** built-in defaults, per-device patterns in the Files plugin settings, optional per-channel extras;
   additive only (section 9, item 5).
3. **Persistence:** in memory, with a one-tap restart; the persisted-record option stays documented (7.1) but is not
   implemented.

4. **Web viewer:** after the app, in its own PR. The subscriber endpoint authenticates with a one-time ticket
   (section 5), so the web page needs no server change.
5. **Failure context (8.2):** `context_lines` default 20 (max 50) per watch; retention is one server-wide value,
   `watch.failure_context_retention_hours`, default 48.
6. **Snapshot read bound:** 64 KiB for live backlog, 256 KiB for snapshots, both still capped by `backlog_lines`
   (max 1000), 4 KiB per line, and the ring buffer size.
7. **Shared helpers:** a new package `pai.flows` (not `pai.sessions`, not `pai.common`), extracted only after
   channels exist; see section 10.

4a. **LLM analysis:** on demand only (level 1), with tools disabled, sanitized plain-text output, a third device switch
   `allow_log_analysis` (off by default), cost and rate limits; triggered analysis later; continuous not planned
   (section 4.5).

### Still open

8. Which operators matter first: search and filter, extract and chart, or windowed math? The build order in 4.4
   assumes that order; say so if it should change.
9. Is the 8-operator limit and the per-item CPU budget right, or should they be measured first and then fixed?
10. Should saved view presets stay local to the app, or sync across the user's devices (server storage)?
11. Analysis window cap (500 lines or 32 KiB) and rate limit (6 per minute): right defaults, or measure first?
12. Should analysis refuse unless a local model route exists, or only warn that a third-party provider will see the lines?
