# Large Value Spilling

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-009 |
| Title | Spill referenced values over 64 KiB to the `ArtifactStore` |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | **Implemented** 2027-01-02 as step 3 of PAI-ORCH-047, for texts ([large_data.md](../large_data.md), section 8.3) |
| Created / Updated | 2026-12-11 / 2027-01-02 |
| Version | 2.0 |
| Related | [large_data.md](../large_data.md) (PAI-ORCH-047: this is its step 3), [task_output_transfer.md](../dag_planner/task_output_transfer.md), [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) |
| Implementation references | `planning/references.py` (`MAX_INLINE_BYTES`, `resolve_parameters`), `transfer/artifacts.py` (`ArtifactStore`, `add`, `create`, `sweep`, per-user quota `MAX_PER_USER`, TTL), `transfer/staging.py` (`FileStager`), builtin `artifact.create` |

## 1a. What Was Built

The proposal below left four questions open. The answers:

| Question | Answer |
|---|---|
| Which parameters accept a spilled value? | Texts for a file, note or document, and the text a model reads (`planning/large_values.py`). Up to 256 KiB. Lists and everything else stay bounded at 64 KiB |
| How does a tool get it? | It does not know. `TaskManager` puts the text away when it makes the task (`kept_values` in the metadata) and back for the call, so authorization, question, trace and app see the beginning and the length |
| Quota and time | 64 per user, apart from the user's files; one hour; deleted when the step has worked or the chat is deleted; survives a restart like every artifact |
| Taint | Unchanged: it is worked out from the producer before the text is put away |

Tests: `tests/tasks/test_kept_values.py`, `tests/planning/test_task_references.py`.

## 2. Problem

An inline reference whose value exceeds 64 KiB fails the consumer with `reference_too_large` (`references.py` ~line 220). A long search
result or document body therefore cannot flow from one task to the next.

## 3. Goals and non-goals

Goals: large values move between tasks without entering prompts or traces. Non-goals: S3/other backends, dedup, compression (rejected, ADR-0002).

## 4. Current implementation

Over 64 KiB = failure. `ArtifactStore` holds per-user files with a TTL, sha256 and an owner check, capped per user (`ArtifactError` when over `MAX_PER_USER`). Since 2026-12-13 it survives a restart (sidecar metadata, TTL not extended, checksum re-checked on first read; ISS-0002 fixed, see [durable_state.md](durable_state.md) 5.2).

## 5. Proposed design (replaced by section 1a)

On resolve, a value above the limit is written to the store (`create`, owner = the request's user) and the consumer receives a handle only if its parameter accepts a file handle (the existing file-parameter rule, `planning/artifacts.py`); for text parameters it still fails with a clear code, because the value must not be pasted into a prompt. Open: which consumer parameters accept an artifact handle; quota and TTL for spilled values; taint stays (an artifact from an untrusted producer is tainted); trace records a descriptor and artifact id, never contents.

## 6. Implementation plan

| Step | Task | Status |
|---|---|---|
| 1 | Decide which parameters accept spilled handles | Done |
| 2 | Spill when the task is made (`TaskManager`), not in the scheduler | Done |
| 3 | Quota/TTL and restart semantics | Done |
| 4 | Tests: over-limit reference, quota exceeded, text gone | Done |

## Deep audit 2026-12-11

ISS-0001 confirmed: `resolve_parameters` raises `reference_too_large` above `MAX_INLINE_BYTES` (64 KiB), asserted by `test_resolve_refuses_what_cannot_be_passed`. ISS-0002 confirmed by reading: `ArtifactStore.start()` deletes every `art_*` file and items live in memory, so a spill that must survive a restart needs a persisted index. The reference size check happens inside the scheduler just before `TaskManager.run`, so a spilled value would also change what the confirmation dialog shows (the dialog sees resolved parameters today).

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 0.1 | Initial proposal | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-13 | 1.2 | The restart question (ISS-0002) is designed in [durable_state.md](durable_state.md) section 5.2: a persisted artifact index; a spill builds on it | PAI-ORCH-025 |
| 2026-12-13 | 1.3 | ISS-0002 fixed: artifacts now survive a restart (sidecar metadata, TTL unchanged); a spill can rely on it | ISS-0268 |
| 2027-01-02 | 2.0 | Built for texts up to 256 KiB (section 1a) | PAI-ORCH-047, step 3 |
