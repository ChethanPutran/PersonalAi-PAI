# Memory Provenance (which chats a remembered fact came from)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-012 |
| Title | Per-session provenance of memory, and forgetting one session |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | Implemented, always on (`tests/memory/test_memory_forget_session.py`, `tests/memory/test_knowledge_graph_container.py` against a real Neo4j) |
| Created / Updated | 2026-12-29 / 2026-12-29 |
| Version | 1.0 |
| Related | [memory_curation.md](memory_curation.md) (PAI-MEM-011), [memory_stores.md](memory_stores.md) (PAI-MEM-005), [chat_deletion.md](../09_api_and_server/chat_deletion.md) (PAI-API-009) |
| Implementation references | `memory/sources.py`, `memory/session_forget.py`, `memory/manager.py` (`forget_session`, `mark_sessions_deleted`), the `forget_session` of each store |

## 2. Problem Statement

Facts are merged: "I live in X" said in three chats is ONE fact, one graph node and one index entry. When a chat is deleted, what only that chat taught must go, and what another chat also said must stay. Nothing recorded where a fact came from, so neither was possible.

## 3. Goals and Non-Goals

- Goal: deleting a session leaves nothing that only that session said, in any memory layer.
- Goal: a fact another chat also stated survives, with the value THAT chat gave.
- Non-goal: a user-facing "forget X" command.

## 5. Proposed Design

1. **Sources.** Every fact carries `sources`: session id, value, evidence and time of each chat that stated it (`FactSource`, newest 50). Graph nodes and relations carry a `sessions` list, workflows a list of `WorkflowSource`, quarantine records a `session_id`; episodic, short-term, vector and summary records already had one.
2. **Forgetting** (`forget_session`): for each fact the session's source is removed. None left: the fact, its index entry and its graph element are deleted. Some left: the value of the newest remaining source is restored through `MemoryGuard` and indexed again. Workflows are rebuilt from the remaining sources. The session's episodes go last, because they are the evidence for old items.
3. **Older items** (stored before this change, no sources) are matched by evidence: the value is quoted in the session's episodes and was written within 10 minutes of one.
4. **Late writes.** Curation runs in the background after the reply. A deleted session id is remembered (`mark_sessions_deleted`), and every write for it is refused, checked again after the model call.
5. **On disk.** Both SQLite memory databases use `PRAGMA secure_delete`, so deleted text is overwritten and not left in free pages.
6. **Result.** A count per layer; `-1` means the layer could not be cleaned and the caller tries again. Repeating is safe.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/memory -q`: shared facts, restored values, older items, late writes, a store that is down, other users.

## 10. Known Limitations and Future Work

- An older graph entity without sources can stay when Neo4j is down at the moment of deletion: its evidence is gone by the retry.
- More than 50 chats stating one fact: the oldest sources are dropped, so the fact goes when the newest 50 are deleted.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-29 | Added (ISS-0461). The vector index replaces an existing id (ISS-0462) |

## 12. References

- [chat_deletion.md](../09_api_and_server/chat_deletion.md)
