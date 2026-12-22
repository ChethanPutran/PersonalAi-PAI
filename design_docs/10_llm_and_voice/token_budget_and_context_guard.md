# Token Budget and Context-Window Guard

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-009 |
| Title | A per-route token budget: prompt + output must fit the model's context window |
| Module | [10 LLM and voice](README.md) |
| Status | Approved |
| Implementation status | Implemented (router check, clamp, classification, calibration, planner; verified by `tests/llm/test_context_window.py` and `tests/planning/test_planner_context_full.py`). Shrinking on `PromptTooLarge` is PAI-MEM-007 (not yet) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [llm_router_and_providers.md](llm_router_and_providers.md), [model_registry_and_pricing.md](model_registry_and_pricing.md), [prompt_shrinking.md](../05_memory_and_context/prompt_shrinking.md) (PAI-MEM-007), [rolling_conversation_summary.md](../05_memory_and_context/rolling_conversation_summary.md) (PAI-MEM-008), [task_graph_design.md](../01_orchestration/dag_planner/task_graph_design.md) |
| Implementation references | `llm/context_window.py` (`ContextGuard`, `PromptTooLarge`, `ContextFull`), `llm/router.py` (`set_context`, `_check_context`, `_after_response`), `config/models/llm.py` (`LLMContextConfig`), `config/model_registry.py` (`context_windows`), `config/reload.py` (`llm` group), `planning/goal_decomposer.py`, `agent/loop.py`, `api/routes/chat.py` |

## 2. Problem Statement

Nothing in PAI checks that a prompt plus the requested output fits the context window of the model that will serve it.

Observed failure (trace `5804adb9`, 2026-12-11): the goal "find the 3 largest log files ... send that file to my phone, and notify me" planned fine
with 8,592 prompt tokens. The coverage re-plan "widened" the capability families and the prompt grew to 16,299 tokens. The local vLLM server
(`pai-llm-server`, Qwen3-32B-AWQ) runs with `--max-model-len 16384`, so about 85 tokens were left. The model wrote 269 characters, the server
answered `finish_reason: length`, the planner retried with a doubled `max_tokens` (6000 to 12000, which cannot help: the limit was the
context, not `max_tokens`), failed again, and the user saw "truncated at max_tokens=12000. Either raise max_tokens or reduce the capability
list". Both the cause and the advice in the message were wrong.

Limitations that made this possible:

- The only output control is a fixed number per call site (`PLANNER_MAX_TOKENS = 6000`, `chat_reply_max_tokens: 500`, `llm_provider.max_tokens: 4096`).
- `prompt_breakdown` estimates prompt tokens per part but only writes them to the trace; nothing acts on the estimate.
- `context_length` in `config/models.yaml` is display metadata and can be wrong (registry: 33K for Qwen3-32B; the server: 16,384).
- `finish_reason == "length"` is read as "output budget too small" everywhere, even when the context was full.
- Every route is affected (planner, chat reply, agent loop, capability selector, admin AI), not only the planner.

## 3. Goals and Non-Goals

### Goals
- One place (`LLMRouter`) that knows, per route, the usable context window, and checks every request against it before the call.
- Clamp the requested output (`max_tokens`) to what remains after the prompt, with a safety margin.
- When the prompt alone does not fit, say so plainly ("prompt too large for the model's context") and let the caller shrink it ([PAI-MEM-007](../05_memory_and_context/prompt_shrinking.md)), instead of calling the model and reporting a misleading truncation.
- Make the real window configurable per deployment, because the serving limit (a vLLM flag) is not readable from the backend.
- Record the budget in the trace so a failure is diagnosable from it.

### Non-Goals
- Exact tokenization. A cheap estimate plus a margin is enough; a provider's own count (usage on the last response) refines it.
- Choosing a bigger model automatically.
- Compressing or summarizing anything. That is PAI-MEM-007 and PAI-MEM-008.
- Voice speech-to-text / text-to-speech limits.

## 4. Current Implementation

- `LLMRouter.generate_request(request, route=...)` and `stream_request` pick a provider and model for the route, run `UsageGuard.check`, call the provider, and record cost. They do not look at prompt size.
- `LLMRequest.breakdown` (set by the planner) is carried to the trace; `llm/breakdown.py:estimate_tokens` is a character-based estimate.
- Planner (`goal_decomposer.py:~486`): `budget = self.max_tokens` (6000); on `finish_reason == "length"` it retries once at double; if still `length` it raises `ValueError("... truncated at max_tokens=...")`.
- Registry (`model_registry.py`): `context_length` and `max_output_length` are parsed (`33K`, `1.1M` forms) and exposed at `GET /system/models`; nothing else reads them.
- `llm/provider.py:93` lists `context_length_exceeded` as a provider error class "caller must shrink", but no caller does.

## 5. Proposed Design

### Components

**`ContextWindow` resolution** (`pai/llm/context_window.py`, new). For a route, the usable window in tokens, first match wins:

1. `llm_context.windows.<model id>` in config (deployment override: the number the serving stack really uses; reloadable).
2. `context_length` from `models.yaml` for that model.
3. Unknown: no clamping, one warning at startup per route (today's behavior).

`models.yaml` gets a note that `context_length` must equal what is served. The startup model check warns when a configured route's window is unknown.

**`TokenBudget`** (same module): `window`, `prompt_tokens` (estimate), `margin`, `max_output`, `available = window - prompt_tokens - margin`.

**Check in `LLMRouter`** (before the provider call, in `generate_request` and `stream_request`):

```
est   = estimate_tokens(all message text) + image allowance
avail = window - est - margin            # margin = max(256, 3% of window); estimates run low on code/JSON
if avail >= min_output:                  # min_output = 256
    request.max_tokens = min(request.max_tokens, avail)   # clamp, never raise
else:
    raise PromptTooLarge(route, window, est, over_by=min_output + margin - (window - est))
```

`PromptTooLarge` is a typed error (subclass of the LLM error base, not retried, not counted as provider failure). It carries `over_by`, so a caller knows how much to cut.

**Truncation classification.** After a call, `finish_reason == "length"` is split by cause: if `prompt_tokens(reported) + completion_tokens(reported) >= window - small slack`, it is `context_full`, else `output_cap`. Only `output_cap` triggers the planner's doubled retry (the retry is also bounded by `avail`). `context_full` raises `ContextFull`, with its own message.

**Estimate refinement.** The router keeps, per route, the ratio `reported_prompt_tokens / estimated` over the last N calls (N = 20) and scales the estimate by it (bounded 0.8 to 1.5). The first calls use the plain estimate and a larger margin.

### Data Models and Contracts

Config (new group `llm_context`, reloadable, added to `LIVE_GROUPS`):

```yaml
llm_context:
  enforce: true                # false = log only (the rollout mode)
  margin_tokens: 256
  min_output_tokens: 256
  windows: {}                  # model id -> tokens, e.g. {"Qwen/Qwen3-32B-AWQ": 16384}
```

Trace attributes on the router's LLM span: `ctx_window`, `ctx_prompt_est`, `ctx_available`, `ctx_clamped_from`, `ctx_result` (`ok|clamped|too_large|context_full|output_cap`).

### Execution Flow

1. Caller builds the request (planner, reply, agent, selector, admin AI).
2. Router resolves the window for the route's model; unknown = skip.
3. Estimate, clamp or raise `PromptTooLarge`.
4. Callers that can shrink (planner, reply, agent) catch `PromptTooLarge`, apply [PAI-MEM-007](../05_memory_and_context/prompt_shrinking.md) with `over_by`, and call once more. Callers that cannot, surface the message.
5. Provider call; classify `length`; record the trace attributes.

### Error Handling

- Unknown window: never block. Fail open.
- Estimate wildly high (rare): `enforce: false` shows it in the trace first; a `windows` override can raise the window.
- `PromptTooLarge` after one shrink attempt: the user gets a plain failed message ("this request is too big for the model's context"), never the max-tokens text. Slash commands call no model and are unaffected.

### Security and Reliability

- Pure arithmetic on text the router already holds; no new data leaves the process, nothing is logged beyond counts.
- Clamping only lowers `max_tokens`, so it can never raise a cost.
- The usage limit check stays first; a refused call costs nothing either way.

## 6. Design Alternatives

| Alternative | Verdict |
|---|---|
| Per-call-site fixes (planner only) | Rejected: the chat reply, agent loop and selector have the same hole. |
| Ask the provider (`/v1/models`, vLLM `max_model_len`) | Kept as a future source: OpenAI-compatible servers differ and gateways hide it; the config override is the reliable one. |
| Real tokenizer per model | Rejected for now: heavy dependency, wrong for gateway-served models; estimate + margin + calibration is enough. |
| Just raise `--max-model-len` | Do it (deployment fix) but it is not a design: the guard is still needed for any window. |
| Raise `max_tokens` on `length` | Rejected: it is the current behavior and is what failed. |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | `llm_context` config group, `ContextWindow` resolution, registry note, startup warning | Done | `config/models/`, `config/model_registry.py` |
| 2 | `TokenBudget`, `PromptTooLarge`, `ContextFull`, router check (log-only first) | Done | `llm/router.py` |
| 3 | Calibration of the estimate from reported usage | Done | `llm/breakdown.py` |
| 4 | Planner: stop the doubled retry on `context_full`, new messages | Done | `planning/goal_decomposer.py` |
| 5 | Trace attributes, admin Traces highlight | Pending | `observability`, admin UI |
| 6 | Tests, flip `enforce` to true by default | Done (enforce on by default) | `tests/llm/` |

## 8. Implementation Status

Implemented except step 5 (trace attributes `ctx_*` are written on the router span; the admin Traces highlight is not done). Deviations: the clamp and refusal live in `LLMRouter` helpers (`_check_context`, `_after_response`) and the truncation cause is returned in `LLMResponse.metadata["truncation"]`; `enforce` defaults to true. Callers other than chat, planner and the agent loop see `PromptTooLarge` as an ordinary LLM error until PAI-MEM-007 lets them shrink and retry; the agent loop and `/chat` treat it as expected (no retry, no traceback). The deployment-side fix for the observed failure (raise `--max-model-len`, and set `llm_context.windows` to the same number) is still needed: the registry says 33K for Qwen3-32B while the server runs 16,384.

## 9. Testing and Validation

- Unit: window resolution order; clamp arithmetic; `PromptTooLarge.over_by`; unknown window passes through; `enforce: false` never raises.
- Router with a fake provider: prompt 16,299 on a 16,384 window raises `PromptTooLarge` and makes no provider call; prompt 8,592 is clamped to the remainder.
- Classification: a fake `length` with reported usage at the window is `context_full`; below it, `output_cap`.
- Planner regression for trace `5804adb9`: no doubled retry on `context_full`; the user message names the context, not `max_tokens`.
- Acceptance: no request reaches a provider with `prompt + max_tokens` above a known window.

## 10. Known Limitations and Future Work

- The estimate is not exact; the margin and calibration reduce, not remove, near-limit failures.
- Image tokens are a flat allowance per picture until the vision path reports real counts.
- Reading the window from the server (`max_model_len`) automatically.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.1 | Implemented steps 1 to 4 and the tests; `enforce` defaults to true (was proposed as log-only first): with no window known nothing is checked, and a known window only refuses a prompt that cannot be answered | Request to implement |
| 2026-12-11 | 1.0 | Initial design | Trace `5804adb9`: widened re-plan prompt filled the 16,384-token window; misreported as a `max_tokens` truncation |

## 12. References

- [PAI-LLM-001](llm_router_and_providers.md), [PAI-LLM-002](model_registry_and_pricing.md), [PAI-LLM-003](usage_limits_and_cost_tracking.md)
- [PAI-MEM-007](../05_memory_and_context/prompt_shrinking.md), [PAI-MEM-008](../05_memory_and_context/rolling_conversation_summary.md)
- Source: `src/pai/llm/router.py`, `src/pai/llm/breakdown.py`, `src/pai/planning/goal_decomposer.py`

## 13. Change 2026-12-22 (ISS-0212)

`LLMRequest.min_output_tokens` lets a caller say how much room its answer needs; `ContextGuard.check(min_output=)` then raises `PromptTooLarge` (now with `min_output`) for a prompt that fits but leaves less, so the caller shrinks instead of being clamped to a cut-off answer. The planner sets it to `PLANNER_ROOM_TOKENS` (capped by its budget). The agent loop answers `PromptTooLarge` by halving the number of full observations it sends (down to none) and asking again without using a retry. Tests: `tests/llm/test_context_window.py`, `tests/agent/test_loop.py`. Still open: the chat reply path does not set `min_output_tokens`.
