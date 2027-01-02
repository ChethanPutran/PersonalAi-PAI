# 05 Memory and context

| Field | Value |
|---|---|
| Document ID | PAI-MEM-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `tests/memory`: 69 passed) |

## Responsibilities

Remembers what the user said and did across requests, safely, and hands the planner and the reply step a small, sanitized
block of it. Also owns the per-request working context (sessions, recent turns). It does **not** own chat history storage
(database, see [orchestration](../01_orchestration/README.md)) or the document index (documents family).

## Packages

| Package | Role |
|---|---|
| `src/pai/memory/` | `MemoryManager` (only writer), six stores, `MemoryCurator` (model, PAI-MEM-011) with `FactExtractor` as fallback, typed recall models |
| `src/pai/memory/safety/` | `MemoryGuard`, `MemoryScanner`, `RecallSanitizer`, typed models; its own `README.md` |
| `src/pai/orchestration/execution_context.py` | `ExecutionContext`, `ContextManager` (sessions, history) |
| call sites | `TaskOrchestrator` (store after reply, recall for reply), `GoalDecomposer` (recall for planning), `builtins/assist.py` (`memory.search`) |

## Documents

| Document | Scope | Design status | Implementation |
|---|---|---|---|
| [memory_architecture.md](memory_architecture.md) (PAI-MEM-001) | layers, write path, read path, lifecycle | Approved (as built) | Implemented (Verified, 69 passed) |
| [context_management.md](context_management.md) (PAI-MEM-002) | `ContextManager`, sessions, `ExecutionContext` | Approved (as built) | Implemented (read, not Verified by a dedicated suite) |
| [memory_safety_guard.md](memory_safety_guard.md) (PAI-MEM-003) | `MemoryGuard`, scanner, recall sanitizer, CLAUDE.md claim check | Approved (as built) | Implemented (Verified) |
| [recall_for_prompts.md](recall_for_prompts.md) (PAI-MEM-004) | `recall`, `recall_for_prompt`, stale-claim filter, call sites | Approved (as built) | Implemented (Verified) |
| [memory_stores.md](memory_stores.md) (PAI-MEM-005) | one table of the six stores | Approved (as built) | Implemented; knowledge graph Partially Implemented (write-only) |
| [memory_isolation_deep_audit.md](memory_isolation_deep_audit.md) (PAI-MEM-006) | two-user isolation per read path, guard bypass matrix, recall injection, user deletion | Approved (audit record) | Verified by running; long-term `UNIQUE(key)` bug (High) open |
| [prompt_shrinking.md](prompt_shrinking.md) (PAI-MEM-007) | what to cut, in what order, when a prompt exceeds its token budget | Approved | Partially Implemented (planner and reply; agent loop pending) |
| [rolling_conversation_summary.md](rolling_conversation_summary.md) (PAI-MEM-008) | guarded per-session running summary of turns older than the live window | Approved | Implemented, off by default (verified against fakes) |
| [plan_lessons.md](plan_lessons.md) (PAI-MEM-009) | plan mistakes remembered as closed-set pitfall codes and shown as fixed hints | Approved | Implemented, off by default (verified against fakes) |
| [memory_inspector.md](memory_inspector.md) (PAI-MEM-010) | dev-only admin tab: every layer per account plus what each recall returned | Approved | Implemented |
| [memory_curation.md](memory_curation.md) (PAI-MEM-011) | a model decides, per turn, which facts / entities / gist to keep; code checks the user's own words | Approved | Implemented, on by default (fakes + live local model) |
| [memory_provenance.md](memory_provenance.md) (PAI-MEM-012) | which chats each fact, graph element and workflow came from; forgetting one chat | Approved | Implemented (real Neo4j and Chroma tests) |
| [situation.md](situation.md) (PAI-MEM-013) | live picture of devices, running work and recent failures for planner, agent and suggestions | Draft | Built, off by default |
| [repair_lessons.md](repair_lessons.md) (PAI-MEM-014) | what repaired a step, and names the user confirmed | Approved | Implemented |

## Related ADRs

None yet for this module. Candidates: whether the knowledge graph should be read back or removed; whether stores should enforce
per-user access themselves.

## Cross-module dependencies

Security (`PromptGuard` pattern sets reused by the scanner), orchestration (call sites), observability (spans on every store call),
event bus (`memory.stored`, `memory.quarantined`, `memory.recalled`, `memory.consolidated`), config (`memory:` group).

## Known gaps (module level)

- Knowledge graph is written but never read back into prompts. On by default since 2026-12-17 (`pai-neo4j` in compose, reconnects when Neo4j starts after the backend).
- Per-user isolation is enforced by most stores but not by `VectorStore.search` or `LongTermMemory.retrieve`; safe today only because the sole callers filter.
- `MemoryManager.clear_session` clears every user's short-term records when called with no id, and has no caller; `/clear` leaves memory untouched.
- `memory_cleaner.py` is misnamed duplicate code; `agents/base.py` calls non-existent `MemoryManager.remember`/`recall(type, query)`.
- No dedicated test for `ContextManager`, the stale-claim filter, `sweep_stale_capability_memories`, `KnowledgeGraph`.

## Not audited

Embedding model loading and Chroma persistence internals (`vector_store.py` 639 lines read for the search/add surface only);
real Neo4j behaviour; `tests/leaks` memory-growth tests; the Flutter/admin screens that show memory or sessions; the chat-history
tables in the database; `agents/` stubs beyond the two call lines noted.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audit: source read, tests run, five documents written |
