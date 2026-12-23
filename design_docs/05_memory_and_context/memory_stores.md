# Memory Stores

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-005 |
| Title | The six memory stores (one table) |
| Module | [05 Memory and context](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (knowledge graph: Partially Implemented, write-only) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.4 |
| Related | [memory_architecture.md](memory_architecture.md), [memory_safety_guard.md](memory_safety_guard.md) |
| Implementation references | `src/pai/memory/{short_term,episodic,long_term,vector_store,knowledge_graph,procedural}.py`, `config/models/memory.py` |

## 2. Current implementation

| Store | Backing | Who may write (guard matrix) | Per-user rule on READ | Quarantined data | Bounds |
|---|---|---|---|---|---|
| Short-term (`ShortTermMemory`) | in-process `deque`, TTL `ttl_seconds` (86400), `size` max; lost on restart; only backend `memory` (`create_short_term_memory` raises `NotImplementedError` otherwise, `short_term.py:187`) | any source | `get_recent` raises `ValueError` without `user_id` (`short_term.py:104`) | never added; also filtered on read (`:119`) | deque maxlen |
| Episodic (`EpisodicMemory`) | SQLite `episodes` table (`data/episodic.db`, aiosqlite) | any source | `search_text`, `get_recent`, `count` call `_require_user` (`episodic.py:20-22`) | stored flagged (importance 0.0) for forensics; filtered on read (`:222,255`) | `prune`: `episodic_retention_days` 180, `max_episodes_per_user` 5000 |
| Semantic (`VectorStore`) | ChromaDB (`data/chroma`, collection `pai_memory`), sentence-transformers embedder; falls back to an in-process list when Chroma is unavailable | user, assistant, system | NOT enforced by the store: `search(query, where=...)` takes an optional filter (`vector_store.py:450`); the manager always passes `{"user_id": {"$eq": ...}}` (`manager.py:943-946`) | only clean, successful turns are ever added | `delete_many`, `delete_by_metadata`; no age-based retention was found in the store |
| Long-term (`LongTermMemory`) | SQLite `memories` table (`data/long_term.db`), preference key per user | USER and SYSTEM only | `get_preference_record`, `get_relevant`, `count_preferences` require `user_id` (`long_term.py:214,234`); `retrieve(query)` does NOT (`long_term.py:303-343`) | never stored (a QUARANTINE verdict for a preference is refused outright) | `max_preferences_per_user` 200; `consolidate` drops rows older than 30 days AND importance < 0.2 |
| Knowledge graph (`KnowledgeGraph`) | Neo4j (optional, `knowledge_graph.enabled`, on in config.yaml since 2026-12-17; the `pai-neo4j` compose service, address from `NEO4J__URL`; a graph down at start reconnects on a later write, at most every 30 s, but not after a refused password); node ids `<user>:<kind>:<slug>` | USER and SYSTEM only | write-only: nothing reads it back | n/a | labels and relations validated by regex before being interpolated into Cypher (`knowledge_graph.py:33`) and drawn from `_GRAPH_MAP` |
| Procedural (`ProceduralMemory`) | JSON file `data/procedural.json` (`WorkflowFile` v2, `{user: {goal_pattern: Workflow}}`), atomic `.tmp` replace | USER and SYSTEM only | `add_workflow`, `get_workflow` raise `ValueError` without `user_id` (`procedural.py:82,109`) | n/a (steps are validated capability ids, `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`) | 20 steps, 200 workflows per user (oldest dropped); legacy ownerless file is discarded, not shared (`procedural.py:61-69`) |

Notes:
- The two SQLite memory databases are separate from the main PostgreSQL database (CLAUDE.md "Main database").
- Short-term records and episodic records share the `MemoryRecord` dataclass; `content` is the dict `{"query", "response"}` for turns.
- Facts come from `MemoryCurator` (`curation.py`, a model, PAI-MEM-011) with code-checked evidence; when it is off or fails, from `FactExtractor`. `FactExtractor` (`extraction.py`) is rule-based and closed-vocabulary: names, city, a few profile keys, likes/dislikes/prefers,
  at most 5 facts per message, statements only, clause-like values dropped. Only user-authored text is passed to it
  (`manager.py:677-678`, only when the user verdict is ALLOW).
- `models.py:MemoryRecord` clamps importance to 0..1.

## 3. Status with evidence

Implemented. `tests/memory/test_memory.py` covers short-term newest-first and per-user, long-term per-user, episodic per-user search,
vector add/find; `test_sqlite_path.py` covers URL-to-path resolution; `test_memory_pipeline.py` covers isolation in every layer
(`test_users_are_fully_isolated_in_every_layer`). Run 2026-12-11: `tests/memory`: 69 passed. Since 2026-12-14 `tests/memory/test_knowledge_graph_container.py` runs `KnowledgeGraph` against a real `neo4j:5.22` started with `docker run` (skipped without Docker): entities and relationships, MERGE does not duplicate, one user's graph never holds another's entities, injection-shaped labels/relations are refused before any query, the unique-id constraint exists and a failed write is swallowed, a wrong password leaves the graph unavailable and every call harmless (5 passed, about 75 s). Not run: a
downloaded embedding model (the vector test uses a `tmp_path`; whether it exercised Chroma or the fallback was not checked).

## 4. Known limitations

- Per-user isolation of the vector index and of `LongTermMemory.retrieve` depends on the caller, not on the store (rows above). No
  current caller misuses them: `retrieve` has no caller outside the class; `vector_store.search` has one (the manager).
- `ShortTermMemory.get(memory_id)` and `EpisodicMemory.get(memory_id)` are not user-scoped; neither has a caller outside the package.
- `episodic.get_recent` fetches `limit*3` rows then drops quarantined ones, so a user whose newest rows are mostly quarantined may get fewer than `limit`.
- Preference recall filters by keyword (`get_relevant`, `long_term.py:225-275`), not by embedding.
- Single-process only: short-term and procedural files have no cross-worker coordination.

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-14 | 1.1 | Real-Neo4j container test for `KnowledgeGraph` | The class had no direct test (CI to-do list, PAI-SEC-012) |
| 2026-12-17 | 1.2 | `pai-neo4j` service in `compose.yaml` / `compose.dev.yaml`, graph on in config.yaml, reconnect after a failed start (`RECONNECT_SECONDS`), no-address warning; test `tests/memory/test_knowledge_graph_reconnect.py` | The curator (PAI-MEM-011) writes entities to the graph; the connection was made once at start, so a Neo4j that booted after the backend stayed off until a restart |
| 2026-12-22 | 1.3 | `MemoryManager.clear_session` requires a `session_id` (ValueError otherwise; it used to wipe every user's short-term records). Test `tests/memory/test_memory_pipeline.py::test_clear_session_needs_an_id_and_clears_only_that_session` (ISS-0060). The graph is read by the inspector (`get_user_graph`) but not by recall: still open | Audit finding |
| 2026-12-23 | 1.4 | `VectorStore` runs its Chroma calls in threads of its own; `shutdown` waits for them before it closes the database | ISS-0426: the process crashed |

## 6. Deep audit 2026-12-11

Full results: [memory_isolation_deep_audit.md](memory_isolation_deep_audit.md) (PAI-MEM-006).

- **Bug (High)**: `long_term.db` declares `memories.key TEXT NOT NULL UNIQUE` globally, so only the first user to store a preference key (for example `name`) ever keeps it; the second user's write fails with `UNIQUE constraint failed: memories.key`, is logged and silently dropped (reproduced).
- ISS-0060 CONFIRMED: the knowledge graph is write-only (`get_user_graph` has no caller); `clear_session(None)` clears every user's short-term records (reproduced), and a session id shared by two users clears both users' records.
- There is no per-user purge of any memory store (not on user deletion, not on request).
- Implementation status: Implemented with the defects above; the long-term store's multi-user correctness is NOT Verified.

### Embedder warm-up (2026-12-11)

The vector store loads its embedding model lazily, on the first `search`/`add` (`VectorStore._ensure_embedder`), because torch and the weights take seconds. Stored traces showed that first call as `vector_store.search` of 4 to 6 s (traces 0697b501, fd6ec4c9, 6409408c, 906c4313: the first request after each backend start; the dev stack restarts on every code change), which is what the "slow first memory query" (ISS-0205) was. It was not the SQL stores: `long_term.get_relevant` takes about 1 to 2 ms there. `memory.vector_store.warm_embedder` (default `false` in the schema, `true` in `config/config.yaml`; tests force it off in `isolated_config`) makes `MemoryManager._on_initialize` start `VectorStore.warm()` as a background task; shutdown cancels it; a failure is logged and the model loads on first use as before. Tests: `tests/memory/test_embedder_warmup.py`.

