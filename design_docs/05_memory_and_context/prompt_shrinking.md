# Prompt Shrinking (over-budget compaction)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-007 |
| Title | What to cut, and in what order, when a prompt does not fit its token budget |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | Partially implemented: planner and reply paths done and tested (`tests/prompts/test_prompt_shrink.py`, `tests/planning/test_planner_context_full.py`, `tests/chat/test_reply_shrink.py`); the agent loop is not |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [token_budget_and_context_guard.md](../10_llm_and_voice/token_budget_and_context_guard.md) (PAI-LLM-009), [rolling_conversation_summary.md](rolling_conversation_summary.md) (PAI-MEM-008), [recall_for_prompts.md](recall_for_prompts.md), [context_management.md](context_management.md), [task_references_design.md](../01_orchestration/dag_planner/task_references_design.md) |
| Implementation references | `prompts/shrink.py` (`shrink`, `planner_steps`, `reply_steps`), `planning/goal_decomposer.py` (retry after `PromptTooLarge`), `orchestration/reply_composer.py` (`ReplyComposer.compose`). Before the change: | `planning/goal_decomposer.py` (history 10 x 300 chars, memory 2000 chars, `widen`), `orchestration/orchestrator.py:~1117` (history, `memory_block_max_size`, `tool_summary_block_max_size`), `orchestration/result_block.py` (`fit_json`), `planning/capability_select.py` (`restrict`, `widen`), `agent/loop.py` (`HISTORY_CHAR_BUDGET`, `_messages`) |

## 2. Problem Statement

Each prompt part has its own fixed cut (history, memory, tool results, capability list, attachments), chosen independently. Together they can
exceed the model's window (trace `5804adb9`: 8,592 tokens grew to 16,299 when the re-plan widened the capability families). With
[PAI-LLM-009](../10_llm_and_voice/token_budget_and_context_guard.md) the router will report `PromptTooLarge(over_by)`; something must then
decide what to give up. Today nothing does: there is no shared order, no token-based limit, and the one lossy path (agent loop collapse) is
hand-written text.

## 3. Goals and Non-Goals

### Goals
- A single, deterministic shrink order shared by planner, reply and agent prompts, driven by `over_by` tokens.
- Cut the least valuable and most reconstructible parts first; never cut the user's goal, the output contract or safety instructions.
- Every cut is visible in the trace (what, how many tokens), and the model is told when a block was shortened.
- Shrinking never weakens a guard: guarded, boundary-wrapped blocks stay guarded and wrapped after cutting.

### Non-Goals
- Model-written summaries (that is [PAI-MEM-008](rolling_conversation_summary.md)).
- Changing what recall returns.
- Per-model prompt variants.

## 4. Current Implementation

| Part | Today's limit | Unit |
|---|---|---|
| Chat history (planner) | last 10 messages, 300 chars each (`goal_decomposer.py:~308`) | messages + chars |
| Chat history (reply) | `recent_messages` window in the orchestrator | messages |
| Session history in `ExecutionContext` | `context.max_history` (config 10; code default 50) | messages |
| Memory block | planner 2000 chars; reply `memory_block_max_size` (800) | chars |
| Tool results (reply) | `orchestration.tool_summary_block_max_size` (4000), `fit_json` keeps every list item a place | chars |
| Attachments (reply) | 12k chars per file, 30k total | chars |
| Capability list | retrieval (`capability_retrieval`, default off); `widen` re-adds whole families | capabilities |
| Agent history | `HISTORY_CHAR_BUDGET = 150_000`, older steps become `collapsed` stubs | chars |

None of these knows the model window or the others. Limitations: character units, no priority across parts, no trace of what was cut,
`widen` can nearly restore the full list.

## 5. Proposed Design

### Components

**`PromptShrinker`** (`pai/prompts/shrink.py`, new): takes the named parts (the same `prompt_parts` the planner already builds for
`prompt_breakdown`), a `ShrinkPlan` per prompt kind, and `over_by`; returns the shortened parts, a list of `Cut(part, step, tokens_saved)`
and whether the target was reached. Pure function, no model call, no I/O.

**Order** (first step runs first; stop as soon as `over_by` is covered). Per prompt kind:

| Step | Planner prompt | Reply prompt | Agent prompt |
|---|---|---|---|
| 1 | Drop widened-in families beyond the ones the miss/feedback named (back to the ranked list + named) | Shorten attachment text (tail first, keep head and a "[n chars omitted]" marker) | Collapse the oldest steps (existing `collapsed` text) |
| 2 | Halve history message length (300 to 150 chars) | Re-fit tool results with a smaller `fit_json` budget (every item keeps a place) | Drop `keep` flags older than the window |
| 3 | Cut history to the last 4 messages | Cut history to the last 4 messages | Shrink the observation of the last steps |
| 4 | Memory block to 1000 chars, then 500 | Memory block to 400 chars | |
| 5 | Capability descriptions to the first sentence (names, params and schemas stay) | | |
| 6 | Give up: raise `PromptTooLarge` to the user | Same | Fail the run with `context_exhausted` (existing failure path, new code) |

Never cut: the goal / user turn, the current plan feedback (it is what the re-plan is for), the output-format rules, the boundary markers,
the `requires_confirmation` and safety text, and the capability schemas of capabilities the plan already uses.

### Data Models and Contracts

```python
@dataclass(frozen=True)
class Cut:
    part: str            # "history_block", "memory_block", "capabilities", ...
    step: str            # "halve_history", "drop_widened", ...
    tokens_saved: int

@dataclass(frozen=True)
class ShrinkResult:
    parts: dict[str, str]
    cuts: tuple[Cut, ...]
    reached: bool
```

Config (`orchestration.prompt_shrink`, reloadable): `enabled` (default true once PAI-LLM-009 enforces), `history_min_messages` (4),
`memory_min_chars` (400). The order is code, not config: a reorder could cut a safety block.

Marker text inside a cut block, so the model does not treat a truncated list as complete: `[shortened: N of M items shown]`.

### Execution Flow

1. Router raises `PromptTooLarge(over_by)` (or the caller pre-checks with the same estimate).
2. Caller calls `PromptShrinker.shrink(parts, kind, over_by + margin)`.
3. Re-render the template with the shortened parts (the prompt registry renders from the same parts; no template change except a "shortened" note variable, declared in `_meta.yaml` with a version bump).
4. One retry. A second `PromptTooLarge` is final.
5. Trace: `prompt_shrink` span with `kind`, `over_by`, `cuts`, `reached`.

### Error Handling

- A step that cannot cut anything (already minimal) is skipped, not an error.
- Shrinking that reaches the end without covering `over_by` returns `reached=False`; the caller raises the user-facing message.
- A bug in the shrinker must not block a request that fits: the shrinker only runs after `PromptTooLarge`.

### Security and Reliability

- Cuts happen AFTER `PromptGuard.inspect_request`, on already sanitized and boundary-wrapped text, by removing whole lines, items or tail characters of a block. The shrinker never re-wraps, and never joins text from two blocks, so a cut cannot split or forge a boundary token. A test asserts every cut block still starts and ends with its markers.
- Cutting history or memory can only remove context, never add any, so it cannot introduce an injection. It can drop a safety-relevant earlier turn ("do not touch X"); the marker tells the model the history was shortened, and the planner's guards (confirmation, authorization) do not depend on history.
- Deterministic and offline: same input, same cuts; easy to audit from the trace.

## 6. Design Alternatives

| Alternative | Verdict |
|---|---|
| Ask a model to compress the prompt | Rejected here: adds latency and a place for injected text to persist; kept only for history in [PAI-MEM-008](rolling_conversation_summary.md). |
| One global character cap per prompt | Rejected: cuts the user's goal and schema text as readily as old history. |
| Always shrink (not only when over budget) | Rejected: loses context for no reason; also hurts the prefix cache ([PAI-ORCH planner prompt order](../01_orchestration/dag_planner/task_graph_design.md)). |
| Order in config | Rejected: a misordered list could cut safety text. |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | `Cut`, `ShrinkResult`, step functions (pure) | Done | `prompts/shrink.py` |
| 2 | Planner: wire after `PromptTooLarge`, widen cap | Done | `goal_decomposer.py` |
| 3 | Reply: attachments, tool results, history, memory | Done | `orchestrator.py` |
| 4 | Agent loop: token-based budget on top of `HISTORY_CHAR_BUDGET` | Pending (the agent loop still uses `HISTORY_CHAR_BUDGET`; it only stops retrying a prompt that cannot fit) | `agent/loop.py` |
| 5 | Prompt `_meta.yaml` "shortened" variable (version bump per Prompt Versioning) | Not needed (see Deviations) | `prompts/` |
| 6 | Trace span, tests | Done (attributes on the existing span, no new span) | `tests/prompts`, `tests/planning` |

## 8. Implementation Status

Planner and reply paths implemented; depends on [PAI-LLM-009](../10_llm_and_voice/token_budget_and_context_guard.md) for `PromptTooLarge`.

Deviations from the design above:

- **`shrink` takes a `render(state)` function** and measures the rendered prompt after each step, instead of working on named text parts. A step that does not make the prompt smaller is skipped. This lets the capability list (a dict) and the tool results (re-fitted by `fit_json`) be steps too.
- **Cuts happen BEFORE the guard, which then runs again** on the shortened text (`render` re-runs `PromptGuard.inspect_request`), rather than cutting guarded text. The effect is the same: only guarded text reaches the model, and the template (with its boundary markers) is never touched. The extra inspection happens only on this rare path.
- **No prompt version bump, no "shortened" template variable:** a cut adds a plain marker line in the block (`[earlier messages omitted]`, `[memory shortened]`, `[shortened]`, attachments are marked `truncated` and the template already says so).
- **No `orchestration.prompt_shrink` config:** the shrink runs only after the router refused a call, so there is nothing to switch.
- **Room for the answer:** the amount to cut is `over_by` plus what the output needs (planner 2,000 tokens, reply `chat_reply_max_tokens`), not just the 256-token minimum, because a plan cut off after 300 tokens would fail as `ContextFull`.
- **Trace attributes** `shrink_reached`, `shrink_tokens_before`, `shrink_tokens_after`, `shrink_cuts` are written on the planner and reply spans.
- **Widened capability fallback (`drop_widened`)** returns to the capabilities of the first plan plus the specific ids the miss named, not their whole families.

## 9. Testing and Validation

- Unit: each step reduces tokens and only its own part; order is fixed; stops once `over_by` is covered; never touches the never-cut list.
- Property: any block remains well-formed (markers intact) after any combination of steps.
- Planner replay of trace `5804adb9`: a 16,299-token widened prompt is brought under a 16,384 window with margin and plans correctly (fake model).
- Reply: a 30k-char attachment plus long tool output fits; `fit_json` still keeps every list item a place.
- Acceptance: with a small window the system degrades by shortening, never by sending an over-length request.

## 10. Known Limitations and Future Work

- Capability description trimming can lower plan quality; measure with the planner tests before enabling by default.
- Voice and the capability selector have small prompts and no shrink plan yet.
- Token units rely on the PAI-LLM-009 estimate.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial design | Trace `5804adb9`: widened re-plan overflowed the window, nothing could shrink it |

## 12. References

- [PAI-LLM-009](../10_llm_and_voice/token_budget_and_context_guard.md), [PAI-MEM-004](recall_for_prompts.md), [PAI-MEM-002](context_management.md), [PAI-MEM-008](rolling_conversation_summary.md)
- Source: `src/pai/planning/goal_decomposer.py`, `src/pai/orchestration/orchestrator.py`, `src/pai/orchestration/result_block.py`, `src/pai/agent/loop.py`
