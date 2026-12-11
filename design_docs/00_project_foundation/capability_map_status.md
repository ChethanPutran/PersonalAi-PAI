<!-- Moved from docs/capability-gap-todo.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# PAI capability map: status and TODO

| Field | Value |
|---|---|
| Document ID | PAI-FND-006 |
| Module | [00 Project foundation](../00_project_foundation/README.md) |
| Design status | Snapshot (written against commit 22245d6 on `voice-enabled-features`) |
| Implementation status | Not re-audited; the snapshot is dated and may be stale |
| Moved | 2026-12-11 from `docs/capability-gap-todo.md` |

---

# PAI capability map: status and TODO

Source: the "PAI Capability Map" doc (Claude Docs), compared against the code. The status below was checked by
reading the code on branch `voice-enabled-features` at `22245d6` (grep and file inspection, nothing was run).
Ratings in the map: **Now** = solid with current models and tools, **Near** = works with careful engineering,
**Frontier** = unreliable or unsolved.

## 1. Capability map (from the doc) with PAI status

| Capability | Ideal | Rating | Wedge | PAI today |
|---|---|---|---|---|
| Temporal memory | Graph of people, projects, commitments with provenance, confidence, staleness, user-editable forgetting | Near | High | **Partial** |
| Retrieval (RAG) over personal data | Answers grounded in your files, mail, notes, code, with citations | Now | Low (commodity) | **Yes, basic** (no citations) |
| Bounded agency | Multi-day goals; tiered permissions; reversible by default; full audit log | Near | High | **Yes**, except reversibility |
| Proactivity | Surfaces conflicts, slips, better options; models attention, stays quiet otherwise | Frontier | Medium | **Minimal** |
| Multi-device, local-first | Sync across devices, no central party that reads everything | Near | High | **Multi-device only** |
| Model routing | Small local model for private or fast work; large cloud model for hard reasoning; cost and privacy aware | Now | Medium | **Partial** |
| Tool use via open protocols | MCP tools with per-tool permissions; swappable backends | Now | Medium | **No** |
| Self-verification | Checks its own work, says "I don't know", cites sources | Near | Medium | **Weak** |
| Evaluation and replay | Deterministic replay of agent runs; regression evals on your own tasks | Near | High | **Partial** |
| Multimodal context | Screen, voice, documents, images as inputs | Now | Low | **Yes** |
| Agent-to-agent negotiation | Talks to other people's agents on your behalf | Frontier | Low for now | **No** |
| Honest alignment | Pushes back, flags risky decisions, builds skills instead of dependence | Now (a design choice) | Differentiator | **Partial** |

### Evidence per row

- **Temporal memory.** `src/pai/memory/` has short-term, episodic, vector (Chroma), long-term, procedural and a
  Neo4j graph. Items carry `Provenance` (source + trusted/untrusted) and all writes pass `MemoryGuard`. The graph
  has no `valid_from`/`valid_to` and no edge confidence; a changed fact is not versioned. The only staleness logic is
  `_is_stale_given_capabilities` (drops "I can't take a photo" once the capability exists).
- **RAG.** `src/pai/documents/` indexes uploads (docx and text; no PDF on Android) into a vector search. No citations.
- **Bounded agency.** `src/pai/agent/` ReAct agents pause/resume/cancel, take `max_steps`, and block on `ask_user`.
  Risk classification, consent, per-device remote-access switches and `AuditLogger` exist. Schedules and watchers cover
  multi-day goals. Nothing undoes an action.
- **Proactivity.** Watchers push finished/failed/stuck notifications; the scheduler is cron-style. Nothing surfaces
  conflicts or slips or models attention.
- **Multi-device.** Phone, desktop and server work and execution is routed to the best device. It is a central server,
  not local-first.
- **Model routing.** `LLMRouter` routes by role across OpenAI, Gemini, OpenRouter, AIRouter and Kimi, with prices and
  a per-user cost limit. No local model, no privacy- or difficulty-aware routing.
- **MCP.** No references in `src`, `plugin_registry` or `device`. Tools are PAI plugin manifests.
- **Self-verification.** `PlanVerifier` checks capabilities exist and parameters match the schema. No groundedness
  check, abstention, or citation.
- **Eval and replay.** `scripts/replay_capability_select.py` replays recorded plans for the planner; tracing and cost
  ledgers exist. No run recorder, deterministic replay, eval suite or CI gate.
- **Multimodal.** Realtime voice (`src/pai/voice/`), screen observation (`computer.observe`), document upload, a
  `vision` flag in the model registry.
- **Agent-to-agent.** Nothing found.
- **Honest alignment.** Chat prompt, `PromptGuard`, and ask-first for risky actions exist. No pushback or
  skill-building behavior found.

Overall: about 4 of 12 covered outright and about 5 in part.

## 2. Architecture layers (from the doc)

- **Interface**: chat, voice, notifications across devices.
- **Orchestrator**: planner, router (local vs cloud model), permission gate, scheduler for long-running goals.
- **Memory**: temporal graph plus vector index; every fact carries source, time, confidence.
- **Tools**: MCP servers (mail, calendar, files, browser, code), each behind scoped permissions.
- **Sync and storage**: encrypted, local-first, conflict-free replication between devices.
- **Eval and replay**: records every run (inputs, tool calls, outputs) so it can be re-run and scored.

## 3. Hard problems (from the doc)

1. **Long-horizon reliability**: errors compound over many steps; needs checkpoints, verification, human gates.
2. **Memory correctness over time**: facts change; contradictions and stale entries must be detected, not just retrieved.
3. **Safe permissions**: one wrong irreversible action outweighs many right ones.
4. **Measurement**: no standard benchmark for personal-agent memory or trustworthiness, which is also the opening.

## 4. Startup wedges, ranked (from the doc)

1. **Eval and replay infrastructure for agents**: every team building agents needs it; clear buyer; shares code with PAI.
2. **Temporal-graph memory as a layer** (with a public benchmark): the benchmark builds credibility and distribution.
3. **Local-first personal agent with permissioned tools**: the full product; most work, most competition.

Suggested order: build 1 and 2 as the engine of 3. The harness and benchmark are reusable even if the consumer
product is not the final shape.

## 5. December projects (from the doc)

| Project | Capabilities covered | Deliverable by end of month | Rough progress |
|---|---|---|---|
| Local-first distributed PAI | Multi-device sync, model routing, MCP tools with permissions | Two devices syncing state, routing local vs cloud, one permissioned tool end to end | ~30% (multi-device and permissions exist; sync, local models, privacy routing, MCP do not) |
| Agent eval and replay harness | Evaluation, replay, self-verification | Record and replay a run deterministically; score it against a task suite | ~10% (planner-level replay script only) |
| Temporal-graph memory plus RAG benchmark | Memory, retrieval, correctness over time | Public benchmark with baselines (plain RAG vs temporal graph) and a results table | ~25% (stores and provenance exist; no time-aware graph, hybrid retrieval or benchmark) |

## 6. Open questions (from the doc)

- Who is the first paying user: individuals, or teams building agents?
- Which single capability should PAI be best in the world at?
- What is the minimum permission model that is safe and still usable?
- How will memory quality be judged: synthetic benchmark, real logs, or both?

## 7. TODO: what to add, in build order

Rough effort in brackets. Steps 1 to 3 deliver two of the three December projects; steps 4 to 6 are the distributed
project. The same ideas appear in `TODO.md` under "Roadmap: major features".

### Step 1. Event log and run recorder [~1 week]
Do first: temporal memory, replay and sync all depend on it.
- [ ] Append-only `events` table (id, user, device, hybrid logical clock, type, payload) under `src/pai/storage/`,
  fed from the existing `event_bus`.
- [ ] Wrap `LLMRouter` calls and `orchestrator.execute_action` to record prompts, responses, tool inputs and
  outputs, latency and tokens into a trace (tracing spans and the cost ledger already capture part of this).

### Step 2. Eval and replay [~1-2 weeks]
- [ ] Replay: an LLM client and an executor that serve recorded outputs; change only the prompt or model and diff
  the trace.
- [ ] Suite runner: assertions (right tool called, schema match), LLM judge, trajectory metrics (steps, cost, loops).
- [ ] `pai-eval` CLI that fails CI when success rate or cost regresses past a threshold.
- [ ] "Promote this trace to a test" command.
- [ ] Extend `scripts/replay_capability_select.py` rather than starting over.

### Step 3. Temporal memory and benchmark [~2-3 weeks]
- [ ] Graph edges get `valid_from`, `valid_to`, `source`, `confidence`; a changed fact closes the old edge instead of
  overwriting it (`knowledge_graph.py` and the `MemoryManager` write path, still behind `MemoryGuard`).
- [ ] Contradiction detection at write time (same subject and relation, different object closes the old edge and
  flags the conflict).
- [ ] Time-filtered hybrid retrieval (vector + graph traversal + time filter) in `recall_for_prompt`.
- [ ] User-facing "what do you know about me" screen with edit and forget (API route + Flutter screen).
- [ ] Benchmark: LongMemEval and LoCoMo plus a small own set on updates, contradictions and temporal questions;
  baselines: plain RAG, RAG with recency weighting, optionally Mem0 or Zep.

### Step 4. Model routing: local and privacy-aware [~1 week]
- [ ] Local provider (Ollama or llama.cpp, OpenAI-compatible) in `src/pai/llm/provider.py` and entries in
  `config/models.yaml`.
- [ ] Privacy tag on memory and data; the router never sends private data to a cloud route (`PromptGuard` already
  inspects requests, so the tag check fits there).
- [ ] Difficulty/confidence routing on top of the role routes (reuse the `FastRouter` idea).

### Step 5. MCP tools [~1-2 weeks]
- [ ] MCP client and an `McpExecutor` beside `DeviceExecutor`, `ServerExecutor`, `BuiltinExecutor`.
- [ ] Convert each MCP tool into a capability manifest with `risk` and `requires_confirmation` set by PAI, never
  taken from the server's description (keeps the rule that confirmation never comes from outside input).
- [ ] Allow / ask / deny per tool and per device using the existing consent and risk code; treat MCP output as
  untrusted data, like agent tool output.

### Step 6. Local-first sync [3+ weeks]
- [ ] Daemon per device with a local store, using the step 1 event log; devices exchange logs peer to peer
  (Tailscale or libp2p) and merge by hybrid logical clock.
- [ ] CRDTs (Automerge or Yjs) only for notes and preferences.
- [ ] End-to-end key management between devices (`SECURITY__ENCRYPTION_KEY` is reserved but unused today).
- [ ] Demo: ask on the phone, the agent uses memory written on the laptop, with Wi-Fi off.

### Step 7. Self-verification [~1 week]
- [ ] Citations: document search and memory recall return source ids; new chat prompt version requires
  cite-or-abstain.
- [ ] Groundedness check after the reply; verify step in the agent loop comparing the result to the goal before
  `finish`.
- [ ] Calibrated "I don't know" path.

### Step 8. Bounded agency: reversible by default [~1 week]
- [ ] Capability manifests declare an `undo` action (delete the file just written, un-send within a window, restore
  from trash), recorded in the audit log so "undo the last run" works.
- [ ] Where undo is impossible, force confirmation.

### Step 9. Proactivity [~1 week]
- [ ] Background job over the event log and calendar for conflicts, missed commitments and deadlines.
- [ ] Attention budget: quiet hours, a daily cap, learning from dismissals. Deliver through the existing
  notification and watch push paths.

### Step 10. Honest alignment [~1 week]
- [ ] New chat prompt version with explicit pushback rules, risk flagging, and "explain, don't just do" for learning
  tasks; prompt tests that check it disagrees when it should.

### Step 11. Agent-to-agent negotiation [deferred]
Frontier and low priority. If done, start with one scoped case (for example scheduling between two PAI users) with
every commitment passing through the existing confirmation gate.
