# Large Value Spilling

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-009 |
| Title | Spill referenced values over 64 KiB to the `ArtifactStore` |
| Module | [01 Orchestration](../README.md) |
| Status | Proposed (`TODO.md` item 7) |
| Implementation status | **Not Started** (current behaviour re-verified 2026-12-11) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 0.1 |
| Related | [large_data.md](../large_data.md) (PAI-ORCH-047: this is its step 3), [task_output_transfer.md](../dag_planner/task_output_transfer.md), [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) |
| Implementation references | `planning/references.py` (`MAX_INLINE_BYTES`, `resolve_parameters`), `transfer/artifacts.py` (`ArtifactStore`, `add`, `create`, `sweep`, per-user quota `MAX_PER_USER`, TTL), `transfer/staging.py` (`FileStager`), builtin `artifact.create` |

## 2. Problem

An inline reference whose value exceeds 64 KiB fails the consumer with `reference_too_large` (`references.py` ~line 220). A long search
result or document body therefore cannot flow from one task to the next.

## 3. Goals and non-goals

Goals: large values move between tasks without entering prompts or traces. Non-goals: S3/other backends, dedup, compression (rejected, ADR-0002).

## 4. Current implementation

Over 64 KiB = failure. `ArtifactStore` holds per-user files with a TTL, sha256 and an owner check, capped per user (`ArtifactError` when over `MAX_PER_USER`). Since 2026-12-13 it survives a restart (sidecar metadata, TTL not extended, checksum re-checked on first read; ISS-0002 fixed, see [durable_state.md](durable_state.md) 5.2).

## 5. Proposed design (to be decided)

On resolve, a value above the limit is written to the store (`create`, owner = the request's user) and the consumer receives a handle only if its parameter accepts a file handle (the existing file-parameter rule, `planning/artifacts.py`); for text parameters it still fails with a clear code, because the value must not be pasted into a prompt. Open: which consumer parameters accept an artifact handle; quota and TTL for spilled values; taint stays (an artifact from an untrusted producer is tainted); trace records a descriptor and artifact id, never contents.

## 6. Implementation plan

| Step | Task | Status |
|---|---|---|
| 1 | Decide which parameters accept spilled handles | Not Started |
| 2 | Spill in `resolve_parameters` path (scheduler) | Not Started |
| 3 | Quota/TTL and restart semantics | Not Started |
| 4 | Tests: over-limit reference, quota exceeded, taint preserved | Not Started |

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
