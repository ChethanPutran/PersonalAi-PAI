# Chat Deletion (a deleted chat leaves nothing behind)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-009 |
| Title | Deleting a chat session with everything that exists because of it |
| Module | [09 API and server](README.md) |
| Status | Approved |
| Implementation status | Implemented, always on (`tests/server/test_chat_deletion.py`, the real app) |
| Created / Updated | 2026-12-29 / 2026-12-29 |
| Version | 1.0 |
| Related | [memory_provenance.md](../05_memory_and_context/memory_provenance.md) (PAI-MEM-012), [storage_and_migrations.md](storage_and_migrations.md) (PAI-API-004), [backups.md](backups.md) (PAI-API-008) |
| Implementation references | `chat_deletion/service.py`, `chat_deletion/steps.py`, `storage/session_purge.py`, `api/routes/chat.py`, `TraceStore.delete`, `TaskEventLog.forget`, `AdminHistory.forget` |

## 2. Problem Statement

`DELETE /chat/sessions/{id}` removed the session and its messages. The tasks, plans, notifications, traces, admin history, held files and everything memory had learned stayed, and running work went on (ISS-0461).

## 5. Proposed Design

1. **Stop** what the chat is running: planning, tasks, agents it started.
2. **Database**, one transaction: every row that belongs to the session or to one of its requests, tasks or plans (`session_purge.py`), and a `deleted_sessions` row holding ids only. From here the chat is gone for the user, and the id cannot be used again: a late write is refused, a message to it starts a new chat.
3. **Everything else**, one step per place (`steps.py`): agents, memory (PAI-MEM-012), in-process state, held files, the live event log (memory or NATS), admin history files, traces with their full values. Each step can be repeated.
4. **Until done.** The request answers within 10 s; the rest goes on in the background. All steps run again after 2 minutes, for work that was still writing, and with a growing delay (at most 1 h) while a place fails, also after a restart. The `deleted_sessions` row says what is still open.

**A new store that keeps anything per chat, request or task needs a step in `steps.py`.** A new table with a session, request or task column needs an entry in `session_purge.py`.

### Kept on purpose

| Kept | Why |
|---|---|
| Audit log | Security record of what was authorized (90 days) |
| Usage and cost numbers | They hold no text, and limits depend on them |
| Notes, to-dos, schedules, watches, uploaded documents | The user's own things, with their own delete |

## 9. Testing and Validation

`tests/server/test_chat_deletion.py` runs a chat with a marker word through the real app, deletes it, and looks for the word in every table, file and store; another chat must stay whole. Also: late writes, a place that fails, a message to a deleted chat.

## 10. Known Limitations and Future Work

- Backups made before the deletion still contain the chat until they are rotated out (`backups.keep_last`); restoring one brings it back.
- The server's own log files contain message text until they rotate (5 to 10 days).

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-29 | Added (ISS-0461) |

## 12. References

- [memory_provenance.md](../05_memory_and_context/memory_provenance.md)
