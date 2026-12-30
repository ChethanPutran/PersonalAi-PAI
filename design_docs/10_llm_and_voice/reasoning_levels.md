# Reasoning levels per role (planner thinks, chat does not)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-010 |
| Title | Per-role reasoning level: `llm_reasoning` as none / minimal / low / medium / high, on a gateway and on a local server |
| Module | [10 LLM and voice](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-14 |
| Last Updated | 2026-12-30 |
| Version | 1.1 |
| Related Documents | [PAI-LLM-002](model_registry_and_pricing.md), [PAI-LLM-009](token_budget_and_context_guard.md), [configuration system](../00_project_foundation/configuration_system.md) |
| Related ADRs | none |
| Implementation References | `src/pai/common/enums/llm.py` (`ReasoningEffort`), `src/pai/config/models/llm.py` (`LLMReasoningConfig`), `src/pai/config/app.py` (`llm_reasoning`), `src/pai/llm/router.py` (`_apply_reasoning`), `src/pai/config/model_registry.py` (`check_configured`), `config/config.yaml` |

## 2. Problem Statement

Planning (goal to task plan) benefits from the model thinking first; a chat reply and the voice path need speed and do not. Before this change `llm_reasoning` was an untyped `dict[str, str]` in the Settings editor (a JSON box), existed only for the `airouter` gateway, was not set in `config.yaml` (every role used the model's own default) and had no effect on a local server, whose only switch was the global `llm_provider.thinking` for all roles at once.

## 3. Goals and Non-Goals

### Goals
- Thinking ON for the planner and OFF for chat replies by default, per role, changeable in Settings without a restart (Reload system).
- The extent is a setting: `none` (off), `minimal` / `low` (short), `medium`, `high` (longer).
- The same setting works for a gateway and for a local server.

### Non-Goals
- A token budget for local thinking (vLLM here has an on/off chat-template switch, no graded level; no server flag was assumed).
- Per-request levels chosen by users, or reasoning text shown to users.

## 4. Current Implementation

- `ReasoningEffort` (StrEnum): `none, minimal, low, medium, high`. `LLMReasoningConfig`: one field per well-known role (`planner`, `chat`, `agent`, `admin_ai`, `vision`; empty = the model's own default), extra role names accepted and validated; a value that is not a level is a startup error naming the allowed ones. `as_map()` gives the `role -> level` dict the router and the registry check take. The old YAML shape (`llm_reasoning: {planner: none}`) loads unchanged. The Settings editor renders each role as a dropdown with a description of the levels (a typed model, not a JSON box).
- `LLMRouter._apply_reasoning(request, route, provider)` runs for every call, keyed by the call's route: the planner uses route `planner` (`GoalDecomposer`), the chat reply and the fast router use `chat` (`orchestrator`, `FastRouter`), agents `agent`.
  - provider `airouter`: `reasoning_effort=<level>`, a value the model lists in `config/models.yaml` `reasoning_efforts` (any other would be HTTP 400). A level it does not list becomes the closest one it does: the highest that is not above it, else its lowest (`ReasoningEffort.closest_accepted`, ISS-0489). A model that lists none gets no level.
  - provider `local`: `chat_template_kwargs.enable_thinking = (level != none)` per request. Any level but `none` means "think": a local server has no graded levels. A role with no entry keeps the global `llm_provider.thinking`.
  - a value the caller already put in `request.extra` (`reasoning_effort`, `chat_template_kwargs`) always wins; other providers are untouched.
- `check_configured` warns at startup (and on reload), and the Settings page beside the field, about a gateway model that does not list the chosen level, naming the level used instead (`reasoning_notes`); a local model accepts any level.
- Defaults in `config/config.yaml`: `planner: low`, `chat: none`. The configured planner model (`alibaba/qwen3.7-flash`) lists `[none, low]`, so `low` is the longest think it takes; a longer level is sent as `low`, with a warning. The code default (no `llm_reasoning` key) is every role empty, so a deployment without the shipped file behaves as before.
- Live: `llm_reasoning` is in the `llm` reload group (`config/reload.py`), applied by `LLMRouter.reconfigure`.

## 5. Known Limitations

- Local servers: on/off only (`low` = `high`). A thinking planner uses more of `max_tokens` and is slower; with a local model set `planner: none` if plans are cut off (`docs/installation/local-models.md`).
- Not run against a live gateway or vLLM in this change (tests use the router with mocked HTTP): the quality and latency effect of `planner: low` on `qwen3.7-flash` is unmeasured.
- Ollama ignores `chat_template_kwargs` (use its own `think` setting).
- Voice speech-to-text and text-to-speech models have no reasoning.

## 6. Tests and Validation

`.venv/bin/python -m pytest tests/llm/test_reasoning_route.py tests/config/test_llm_reasoning_config.py tests/admin/test_reload.py -q`: levels per provider, per-role on/off on a local server (including an end-to-end planner-thinks / chat-does-not check on the wire), explicit `extra` wins, unsupported gateway value lowered to the closest accepted one, validation errors, shipped defaults, live reload.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-14 | 1.0 | Typed `llm_reasoning` with five levels, local provider support per role, defaults planner `low` / chat `none` | Owner: planning should think, chat replies should not, with a configurable extent (ISS-0295) |
| 2026-12-30 | 1.1 | A level the model does not take becomes the closest one it does, instead of being dropped; shown in Settings | ISS-0489: a dropped level left the model on its own default, thinking |
