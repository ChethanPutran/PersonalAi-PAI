# Memory Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-001 |
| Title | Memory layers, write path and read path |
| Module | [05 Memory and context](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified for the tested paths: see section 7) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [memory_stores.md](memory_stores.md), [memory_safety_guard.md](memory_safety_guard.md), [recall_for_prompts.md](recall_for_prompts.md), [context_management.md](context_management.md); [request pipeline](../01_orchestration/request_pipeline.md) |
| Implementation references | `src/pai/memory/manager.py` (`MemoryManager`), `memory/{short_term,episodic,vector_store,long_term,knowledge_graph,procedural,extraction,recall_models,models}.py`, `memory/safety/` |

## 2. Problem

A personal agent that remembers must not let remembered text attack a later turn, must never mix two users' memories, and
must keep working when an optional store (vector index, graph) is off or broken.

## 3. Current implementation

`MemoryManager` (a `Manager`, `memory/manager.py:360`) owns six stores and is the only writer (nothing outside `pai.memory` calls a
store's write method: grep over `src/pai` finds no call to `long_term.`, `episodic.`, `short_term.add` or `vector_store.add_*` outside
the package). Per-store detail is in [memory_stores.md](memory_stores.md).

**Write path** (`remember_interaction`, `manager.py:567`; entry from the orchestrator is `store_interaction`, `manager.py:689`):

1. The orchestrator spawns `_store_interaction` after the reply as a tracked fire-and-forget task (`orchestrator.py:690-704`);
   failures are logged, never raised (`orchestrator.py:1521-1535`).
2. `store_interaction` converts the raw result dict ONCE into sanitized `ToolOutcome`s (`_outcomes_from_result`, `manager.py:253`):
   each field is scanned, cut, and replaced by a `[withheld: suspicious tool output]` marker if it looks like an injection; raw
   results are never persisted (`meta.pop("raw_result")`, `manager.py:617`).
3. No `user_id` means nothing is stored (`manager.py:587`).
4. The user text and the reply text each get a `MemoryGuard.inspect_write` verdict (`manager.py:601-602`; see
   [memory_safety_guard.md](memory_safety_guard.md)). A REJECT on either stops the write; a QUARANTINE keeps a flagged episode.
5. Fan-out: short-term (not when quarantined), episodic (always, importance 0.0 if quarantined), vector index (only successful,
   clean turns, after a second SEMANTIC check on the reply), then long-term preferences and the knowledge graph learned from the
   USER's words only (`FactExtractor`, `_learn_from_user`).
6. After a successful turn, the capability ids of completed steps become a procedure (`remember_procedure`, `manager.py:831`).
7. Every `memory.safety.consolidate_every_n_writes` writes (default 50) retention runs (`consolidate`, `manager.py:1094`).

**Read path** (`recall`, `manager.py:896`): scoped to one user, every layer wrapped in its own try/except (a failing layer is
logged and skipped), every item re-sanitized by `RecallSanitizer`. See [recall_for_prompts.md](recall_for_prompts.md).

**Typed models**: `RecallResult`, `RecalledMemory`, `RecalledPreference`, `RecalledProcedure` (`recall_models.py`), `ToolOutcome`,
`Provenance`, `WriteVerdict` (`safety/models.py`), `ProcedureStep` (`procedural.py`). `MemoryRecord` (`models.py`) is the dataclass the
SQLite and in-memory stores share.

**Lifecycle**: `_on_initialize` initializes each backend inside its own span; a backend that fails to start is recorded and skipped
(`manager.py:475-517`), so the manager comes up degraded rather than not at all. Vector store and knowledge graph are optional
(`config.memory.vector_store.enabled`, `knowledge_graph.enabled`; the graph is OFF in `config/config.yaml`).

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/memory -q -p no:cacheprovider`: **69 passed** (2026-12-11). `test_memory_pipeline.py`
covers: all layers populated by a normal turn, poisoned user message quarantined everywhere, poisoned assistant reply not indexed,
tool output sanitized and raw result not persisted, failed turns not indexed or recalled unless retrying, per-user isolation in every
layer, legacy poisoned rows dropped on recall, preference API provenance, write flood, procedures per user, retention every N writes.

## 5. Known limitations

- The knowledge graph is write-only: nothing reads it back into a prompt (`KnowledgeGraph.get_user_graph` and `query` have no
  caller). Recorded as an open issue in the module README (gaps).
- `MemoryManager.clear_session(None)` clears the short-term buffer of every user, and nothing calls it (the `/clear` command clears
  only `ContextManager` history, `commands.py:183-197`).
- `memory_cleaner.py` is not a cleaner: it duplicates the retry-intent regexes of `manager._looks_like_retry` (`memory_cleaner.py:1-21`).
- `knowledge_graph.enabled` is false in the shipped config and Neo4j is an external service: no test touches a real graph.
- `agents/base.py:76,83` calls `memory_manager.remember(...)` and `.recall(memory_type, query)`, which `MemoryManager` does not
  define (older stub agents; not reachable from the orchestrator path).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Replaced the placeholder with an audited design | Design docs system |
