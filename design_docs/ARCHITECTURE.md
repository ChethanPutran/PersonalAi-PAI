# System Architecture

| Field | Value |
|---|---|
| Document ID | PAI-ARCH-001 |
| Last updated | 2026-12-11 |
| Basis | CLAUDE.md architecture section plus the audited orchestration sources. Modules other than 01 are described at overview level only (not yet audited). |

PAI is a distributed personal AI runtime: a natural-language goal becomes a dependency graph of capability calls that run on
the user's connected devices or on the backend. The device that receives a request need not execute it.

## Components and responsibilities

| Component | Responsibility | Module |
|---|---|---|
| `GoalDecomposer` / `Planner` | LLM turns the goal into `TaskSpec`s | [01](01_orchestration/dag_planner/task_graph_design.md) |
| `PlanVerifier` | capabilities exist, parameters valid, references legal, coverage | [01](01_orchestration/dag_planner/task_graph_design.md) |
| `TaskOrchestrator` | hub: commands, fast route, planning, execution, reply | [01](01_orchestration/request_pipeline.md) |
| `CapabilityRouter` / `DeviceSelector` | capability -> plugin -> device | [01](01_orchestration/capability_routing.md) |
| `DAGScheduler` / `TaskManager` | run the DAG, task lifecycle | [01](01_orchestration/dag_planner/dependency_resolution.md), [01](01_orchestration/execution_engine/task_lifecycle.md) |
| `ExecutorManager` (Device, Server, Builtin) | run the capability | [06](06_executors/README.md) |
| `SecurityManager` | authorization, consent, audit | [08](08_security/README.md) |
| `MemoryManager` | recall and guarded writes | [05](05_memory_and_context/README.md) |
| Event bus, WebSocket, SSE | communication | [04](04_communication/README.md) |
| Plugin manager and registry | manifests, install, enable | [02](02_plugin_system/README.md) |
| Device registry, `pai-device` agent | connected devices | [03](03_device_management/README.md) |
| Tracer, `pai.causal` | observability and failure analysis | [07](07_observability/README.md) |
| FastAPI, admin panel, storage | API surface and persistence | [09](09_api_and_server/README.md) |
| Flutter app | user interface | [13](13_frontend/README.md) |

## Execution flow
1. Request arrives (`POST /chat`, voice, schedule, agent action) with the user and `X-PAI-Device-Id`.
2. Slash commands and pending answers short-circuit; the fast route may skip planning for small talk.
3. Planner builds a plan; verifier checks it; manifest-derived confirmation flags are filled in.
4. `DAGScheduler` runs ready tasks through `TaskManager.run`: authorization, optional confirmation, executor.
5. Device tasks go as `invoke` frames over the device WebSocket; backend-only tasks run in `ServerExecutor`; system capabilities in `BuiltinExecutor`.
6. Results flow back; references between tasks are resolved just before each run; the reply is streamed after sanitization.

## Data flow
Task outputs stay in memory for the run; traces keep descriptors and hashes, never values. Files move device to device only through the
approved, checksummed transfer relay. Memory writes go through `MemoryGuard`. See [task_output_transfer](01_orchestration/dag_planner/task_output_transfer.md).

## Communication patterns
Async pub/sub event bus (local queue, optional NATS); WebSocket for device invoke/result and live frames; SSE for streamed replies; REST for everything else.

## External dependencies
PostgreSQL (SQLite supported), LLM providers (OpenAI, Gemini, Anthropic), ChromaDB and sentence-transformers, optional Neo4j and NATS, Firebase push, Docker for managed servers.

## Principles that hold across modules
Confirmation is read from the manifest, never from model output; tool output is untrusted data; remote access is per device and off by default; the backend never imports a plugin artifact. Details: CLAUDE.md and [08 Security](08_security/README.md) (not yet audited).
