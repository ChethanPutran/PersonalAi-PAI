# TODO: suggestions and improvements

Not started. Items are grouped by area; nothing here is a known regression.

## Capability retrieval (planner)
- [ ] Turn on `orchestration.capability_retrieval` and compare traces (`retrieval`, `retrieval_shown`, `retrieval_of`, `retrieval_missed` on the planner span). Raise `capability_retrieval_families` if re-plans are frequent.
- [ ] Wire `context["last_capabilities"]` from the previous turn so follow-ups ("do that again") keep the right capabilities. Until then, short follow-ups with history fall back to the full list.
- [ ] Embedding-based ranker (reuse the existing embedding model) if word matching falls back to the full list too often. Index capability id + description + parameter names per user; re-index on plugin install/remove/enable.
- [ ] Re-run `scripts/replay_capability_select.py` on new traces periodically; only 59 of 160 recorded plans were actually shortened.
- [ ] Send full parameter schemas only for the chosen capabilities and a one-line "also available" list for the rest.

## Document search (RAG)
- [ ] PDF text extraction on Android (docx and text only today). Needs a Dart or native library (e.g. pdfbox-android via the plugin channel) and a test on a real phone; skip encrypted and scanned PDFs with a reason. Remove `kPdfSupportNote` afterwards.
- [ ] "Append" option on the document upload API so files longer than 400 chunks can be indexed in parts.
- [ ] Try real PDF extraction on Linux (`pypdf` is not installed in this environment, so it is untested).
- [ ] Check real search relevance with the embedding model on real documents.

## Plugin settings and devices
- [ ] On reconnect the device applies the backend's saved settings even if a live `plugin.config` frame was refused; decide whether that is right.
- [ ] Linux device: a corrupt local settings file is skipped silently; surface it to the user.
- [ ] Android 10 and older: shared-folder writes depend on the existing storage permission; verify on an old device.
- [ ] Confirm the Linux native files plugin really reads `PAI_FILES_ROOTS` (the `;` separator is confirmed, the reading was assumed).

## Scheduling
- [ ] The planner can create duplicate schedules for one request (seen with two "Call mom" schedules). Dedupe in the planner or in `schedule.create`.

## App
- [ ] Flutter Help screen (the web Help page exists and is linked from Settings).

## Verification and housekeeping
- [ ] Run everything on a real phone and a live backend: restart backend, rebuild/reinstall the Android app, reinstall files 1.1.0, grant All files access, switch on "Index documents", restart the Linux agent.
- [ ] Stop any leftover Gradle daemon (`pkill -f GradleDaemon`).
- [ ] Rotate the exposed Docker Hub token.
- [ ] Known failing tests, unrelated to recent work: `tests/memory/test_memory.py` (stale), `tests/llm/test_airouter_provider.py`, flaky `tests/admin/test_admin_history.py`, consent `conftest` clash when directories run together, Flutter chat golden test hangs.

## Roadmap: major features
Three larger pieces of work. Ideas 1 and 3 share the event log: every memory/fact change is an event.

### 1. Local-first distributed PAI
- [ ] **Daemon per device** (phone, laptop, home server): local store plus an append-only event log; no central server.
- [ ] **Sync**: devices exchange logs directly (Tailscale or libp2p). Each event carries a device ID and a Lamport or hybrid logical clock, so merging is deterministic.
- [ ] **CRDTs** (Automerge or Yjs) only for fields edited concurrently (notes, preferences).
- [ ] **Router** per request: local model (small Qwen/Llama via llama.cpp or Ollama) vs cloud model, using task difficulty, a confidence score and a privacy tag. Data tagged private never leaves the user's devices.
- [ ] **Tools over MCP** with per-tool permissions (allow / ask / deny), an audit log, and per-device scoping (the laptop has files the phone does not).
- [ ] **Hard parts**: offline and reconnect, conflicting memory edits, key management (E2E encryption between devices).
- [ ] **Demo**: ask on the phone, the agent uses memory written on the laptop, and it works with Wi-Fi off.

### 2. Eval and replay harness
- [ ] **Record**: wrap model and tool calls to capture a full trace (prompts, responses, tool inputs/outputs, latencies, token counts).
- [ ] **Replay** with recorded tool outputs for deterministic runs; change only the prompt or the model and see what shifts.
- [ ] **Checks**: assertions (right tool called, output matches a schema), LLM-as-judge for fuzzy quality, trajectory metrics (steps, cost, loops).
- [ ] **Regression gate**: a CLI that runs the suite and fails in CI if success rate or cost worsens beyond a threshold; simple old-vs-new trace diff view.
- [ ] **Test cases from real PAI sessions**: a "promote this trace to a test" command.
- [ ] **Deliverable**: small open-source package whose README shows a real regression it caught in PAI.

### 3. Temporal-graph memory and RAG benchmark
- [ ] **Memory model**: facts as nodes and edges with `valid_from`, `valid_to`, source and confidence. A changed fact closes the old edge instead of overwriting it.
- [ ] **Hybrid retrieval**: vector search + graph traversal + time filter (e.g. "where did I live last year?" resolves via the time filter).
- [ ] **Baselines**: vector-only RAG, vector + recency weighting, optionally Mem0 or Zep (Graphiti).
- [ ] **Benchmark**: LongMemEval and LoCoMo, plus a small own set on knowledge updates, contradictions and temporal questions; report accuracy by question type, not just overall.
- [ ] **Link to PAI**: this is PAI's memory layer; map the idea 1 event log onto it (every fact change is an event).
