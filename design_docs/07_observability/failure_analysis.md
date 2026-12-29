# Failure Analysis (causal graph, diagnosis, replay, proposals)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-003 |
| Title | `pai.causal`: why did this request fail? |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/causal`, 56 passed) |
| Created / Updated | 2026-12-11 / 2026-12-29 |
| Version | 1.4 |
| Related | [execution_trace.md](execution_trace.md), [admin_ai_assistant.md](admin_ai_assistant.md); package README `src/pai/causal/README.md` |
| Implementation references | engine `packages/pai-causal/src/pai_causal/{schema,builder,graph,models,analyzer,compare,patterns,proposals,view}.py` ([PAI-OBS-012](pai_causal_package.md)); PAI side `src/pai/causal/{schema,analyzer,compare,patterns,replay,proposals}.py`, `orchestration/builtins/assist.py` (`request.diagnose`), `api/routes/observability.py` |

## 2. Problem

A failed request is a tree of spans; the visible error is usually a symptom (a step "failed" because an upstream device step was instant, because a permission was denied). Users and admins need the cause and what to do, without a model guessing.

## 3. Current implementation

Stdlib only, offline, read-only (confirmed: the package's non-stdlib imports are none; `causal/*.py` import only `uuid`, `time`, `pathlib`, `dataclasses`, `enum`, `json`, `re`, `typing`, `collections`).

- **Graph** (`builder.py`): from stored `TraceEvent`s or a JSONL file. Nodes: `goal`, `task` (`dag.task:*`, retries `task:<id>#2`), `decision` (`router.resolve`, `orchestrator.route`), `operation`, `observation`; status `ok|failed|skipped|unfinished`. Edges point cause -> effect: `TRIGGERED` (call stack), `DEPENDS_ON` (`TaskSpec.depends_on`), `PRODUCED`, `LIFECYCLE` (same `runtime_task_id`), each with an evidence level; time order alone is never a cause. Side effects are flagged (`marked | parent | after_trace_end`).
- **Diagnosis** (`analyzer.py`): deterministic rules, no model: the step's own error text, the router's recorded rejections (permission not allowed, not installed, incompatible, none), device state in `state.snapshot` (offline, remote use off), task-reference failures, an instant upstream device step (< 5 ms), retries. Confidence `high | medium | low | unknown`; temporal-only candidates are never reported as the cause.
- **Compare / patterns**: `compare(good, bad)` lists differences; `analyze_traces` aggregates repeated causes per device and capability.
- **Replay** (`replay.py`): counterfactual probes (`grant_permission`, `device_online`, `install_plugin`) on a copy of the router's recorded decision; a flipped outcome upgrades the edge to `verified_causal`. Nothing is executed (no capability, model, connection, memory or trace write); capabilities with side effects are `described_only`.
- **Proposals** (`proposals.py`): text steps for the USER, `auto_executable` always False; an in-memory `Ledger` (500 records) judges whether a cause came back.
- **Surfaces**: admin `GET /system/traces/{id}/graph|diagnose|replay`, `/system/traces/proposals`; the `/why` slash command (`request.diagnose`, `assist.py:~121`) restricted to the caller's OWN requests (`summary.user_id != user_id` reads as "I can't find that request", admins get no exception); admin Traces "Why did this fail?" button. Graph view is bounded (400 nodes, 1200 edges). Graphs are built on demand and never stored.

README claims checked: stdlib-only (confirmed), read-only/nothing executes (confirmed by reading `replay.py`/`proposals.py`; `auto_executable` asserted by tests), `/why` own requests only (confirmed, `assist.py` `_diagnose`).

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/causal -q -p no:cacheprovider`: **56 passed** (`test_analyzer`, `test_builder`, `test_proposals`, `test_replay`, `test_surface`). The README itself notes real redacted production traces are not yet part of the tests (fixtures are built "the way the runtime writes them").

## 5. Known limitations

- Rules mirror `pai.plugins.operations.describe_failure` by copy, so wording can drift (README).
- Replay cannot re-run the planner; no planner request/response refs are recorded (README TODO). The optional LLM explainer and the Flutter screen are not built.
- Analysis quality depends on span names and keys the runtime must keep emitting (listed in TRACING.md); renaming one silently degrades diagnosis to `unknown`.
- `Ledger` is in memory; a restart forgets which proposals were shown; nothing reports acceptance.
- Identification of "your own request" relies on the trace summary's `user_id` (first event); see the trace-id collision note in [tracing_architecture.md](tracing_architecture.md).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-29 | 1.4 | A step cancelled together with its request (Stop in the chat, a closed connection, a server restart) is explained as `request_ended`; it was "Unknown" with a raw `CancelledError` | ISS-0466 |
| 2026-12-29 | 1.3 | A step that was stopped is explained (`rule_stopped`): `approval_declined`, `stopped_at_approval`, `stopped`. `TaskManager.cancel` passes its reason to the task's own spans (`cancel_reason` on `task.confirm` / `task.execute`); before, only the `task.cancel` span of the denying request had it | ISS-0457 |
| 2026-12-11 | 1.0 | Replaced the placeholder with an audited design | Design docs system |
| 2026-12-22 | 1.2 | The engine (graph, builder, analyzer core, compare, patterns, ledger, view) moved to the standalone `pai-causal` package with a pluggable span schema and rule list; PAI's schema (`PAI_SCHEMA`), rules, router replay and proposals stay in `pai.causal`, behaviour unchanged ([PAI-OBS-012](pai_causal_package.md)) | ISS-0397 |
| 2026-12-12 | 1.1 | The causal graph has a `REPLACED_BY` edge from a step a replan replaced to its replacement (PAI-ORCH-022), so "why was a new plan generated?" is answered from the trace | ISS-0244 |
