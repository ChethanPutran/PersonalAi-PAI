# Prompt registry and prompt versions

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-002 |
| Title | PromptRegistry, `_meta.yaml` versioning, the usage tracker, and every prompt with its current version |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/prompts` 35 tests passed 2026-12-11 (inside the 204-test foundation run) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [configuration_system](configuration_system.md), [capability routing](../01_orchestration/capability_routing.md) (planner), [document_uploads_index_and_attachments](../12_builtin_plugins/document_uploads_index_and_attachments.md) (attachments_block) |
| Implementation references | `packages/pai-prompts/src/pai_prompts/registry.py` (the registry, standalone package since 2026-12-22, [PAI-FND-009](pai_prompts_package.md); `src/pai/prompts/registry.py` re-exports it), `pai_prompts/config.py` (`PromptRegistryConfig`), `src/pai/prompts/tracker.py`, `src/pai/prompts/shrink.py`, `src/pai/config/models/prompts.py`, `prompts/**/_meta.yaml`, `src/pai/planning/goal_decomposer.py:223-236`, `src/pai/storage/models.py` (`PromptRenderModel`) |

## 2. Problem

Prompts are the most behaviour-critical text in PAI. They must be versioned, strictly rendered, traceable to the exact bytes used, and checked against the variables the code passes.

## 3. Current implementation

**Layout**: `prompts/<id with dots as folders>/_meta.yaml` plus one `<version>.j2` per version (`prompt_id.replace(".", "/")`). `_meta.yaml` carries `id`, `current`, `description`,
`variables` (name -> meaning) and `versions` (version -> `created_at`, `notes`). The registry needs only `current` and the `versions` map.

**`PromptRegistry(PromptRegistryConfig)`** (`pai_prompts/registry.py` in the standalone `pai-prompts` package, [PAI-FND-009](pai_prompts_package.md); config `prompts.registry`: `root: ./prompts`, `frozen: true`, `override_versions: {id: version}`):
- `get(id, version=None)`: version = explicit argument, else `override_versions[id]`, else `current`; a version not listed in `_meta.yaml` raises `KeyError`; a missing file raises `FileNotFoundError`. It never falls back silently.
- Jinja2 `Environment` with `StrictUndefined`, `trim_blocks`, `lstrip_blocks`, `keep_trailing_newline`; `PromptTemplate.render()` turns an undefined variable into a `ValueError` that lists declared variables.
- Each template has a 12-hex `sha256` of its source. In non-frozen mode an edit on disk is picked up on the next `get()` and a changed hash without a version change logs a warning (not fatal).
- Frozen mode: a cache hit (key `id@version-or-auto`) skips re-reading the files.
- `list_versions(id)`, `current_version(id)` read `_meta.yaml`.

**Startup validation**: `GoalDecomposer.initialize()` loads `planning.goal_decomposition` and `chat.reply` at their current version and fails if the template references a variable not declared in `_meta.yaml`
(`goal_decomposer.py:223-236`). I ran the same check over all four prompts: every current template references only declared variables, and every `.j2` file matches an entry in `versions` and vice versa.

**`PromptVersionTracker`**: records `prompt.id`, `prompt.version`, `prompt.sha256`, `prompt.rendered_length` on the span, and (when `prompts.track_usage` and a session factory) a row in `prompt_renders`; a DB failure only logs.
The tracker never stores the rendered text. It is built in `app_context.py:115`.

**Guard configuration** (`PromptsConfig.guard`, `PromptGuardMode` off|warn|sanitize|reject, defaults request `warn`, response `sanitize`) lives in the same config model; behaviour is module 08.

### Prompts (2026-12-11)

| Prompt id | Path | Current | Versions | Used by | Declared variables |
|---|---|---|---|---|---|
| `planning.goal_decomposition` | `prompts/planning/goal_decomposition/` | v1.3.5 | 19 (v1.0.0, v1.0.1, v1.1.0-1.1.2, v1.2.0-1.2.7, v1.3.0-v1.3.5) | `GoalDecomposer` (`goal_decomposer.py:694`) | goal, capabilities_block, memory_block, history_block, is_retry, user_tz, current_time, chat_capability_id, chat_ask_capability_id, source_device, devices_block, plan_feedback, task_references |
| `chat.reply` | `prompts/chat/reply/` | v1.7.0 | 9 (v1.0.0, v1.1.0, v1.2.0, v1.2.1, v1.3.0-v1.7.0) | orchestrator reply step (`orchestrator.py:1166`), `GoalDecomposer.initialize` check | goal, capability_block, memory_block, history_block, prior_results_block, tone, is_retry, modality, intent, clarify_question, clarify_options, attachments_block, raw_answer_block, steps_block, user_profile_block |
| `agent.react` | `prompts/agent/react/` | v1.3.0 | 4 (v1.0.0, v1.1.0, v1.2.0, v1.3.0) | agent runtime (`app_context.py:343`) | agent_name, goal, tools_block, max_steps |
| `admin.assistant` | `prompts/admin/assistant/` | v1.2.0 | 3 (v1.0.0, v1.1.0, v1.2.0) | admin AI (`admin_ai/assistant.py:114`) | tools_block, max_steps, trace_hint |

Notable version steps: `chat.reply` v1.1.0 introduced spotlighted boundaries, v1.2.0 `modality`, v1.2.1 `intent`/clarify, v1.4.0 `user_profile_block`, v1.6.0 `attachments_block`, v1.7.0 `steps_block` and the only-report-what-ran rule.
`planning.goal_decomposition` v1.1.0 was a rewrite (no `type`, safety preamble), v1.2.x added task references, plan feedback, devices, `chat.ask`; v1.3.0 shortened the whole prompt; v1.3.1 renamed `files.create` to `artifact.create`.

## 4. CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| Project Layout lists `chat/reply` "v1.0.0, v1.1.0 (current)" and `planning/goal_decomposition` "v1.0.0 (current)" | **Contradicted (stale)** | current are v1.7.0 and v1.3.1; two more prompts (`agent/react`, `admin/assistant`) exist and are not in that layout block (`prompts/*/_meta.yaml`) |
| Constructor takes `PromptRegistryConfig`, not `Path` | Confirmed | `registry.py:49-60` |
| Templates use `StrictUndefined`, missing variable raises `ValueError` | Confirmed | `registry.py:26-33,62` |
| "In production (`frozen=True`) the cache is locked at startup" | **Partly**: the cache is lazy, filled on first `get()`; only the two prompts checked by `GoalDecomposer.initialize` are loaded at startup, and under a versioned key (`id@v1.7.0`), while callers use `id@auto`. The class docstring ("loaded once at construction") is also inaccurate | `registry.py:44-46,91-92`; `goal_decomposer.py:223-226` |
| The registry warns (not fails) on an unbumped edit | Confirmed, but only in non-frozen mode and only after a prior load of the same key | `registry.py:125-132` |
| `chat.reply v1.6.0` carries attachments (Chat attachments section) | Accurate as history, but v1.7.0 is current | `chat/reply/_meta.yaml` |

## 5. Known limitations

- `PromptRegistry.get` with `version="../x"` is guarded only by the `_meta.yaml` `versions` lookup (a version string not listed raises `KeyError` before any path is built), so path traversal through `version` is not possible; ids come from code.
- `GoalDecomposer.initialize` validates only two of the four prompts; `agent.react` and `admin.assistant` undeclared variables would first fail at render (their tests, `test_agent_react_prompt.py`, `test_admin_assistant_prompt.py`, cover the current versions).
- `tests/prompts/test_prompt.txt` is a leftover text file.
- `_meta.yaml` `created_at` is a free-form string; no tool checks that the `current` version's file is the newest.

## 6. Tests

`.venv/bin/python -m pytest tests/prompts -q -p no:cacheprovider` (35 tests inside the 204 passed): chat reply, goal decomposition (+ task references), agent react, admin assistant prompts.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | `planning.goal_decomposition` v1.3.2 (teaches `/entries/*` for `files.read_many`) | Owner accepted `/entries/*` |
| 2026-12-11 | 1.2 | `planning.goal_decomposition` v1.3.3: static sections first (prefix-cache friendly), same text | Planner latency (ISS-0204) |
| 2026-12-11 | 1.3 | `planning.goal_decomposition` v1.3.4: DEVICES lists offline devices and the kinds with none online; mobile/laptop/desktop wording; never guess a kind | Trace 6965c768 ("notify my mobile" offered the server) |
| 2026-12-11 | 1.4 | `admin.assistant` v1.2.0: source navigation tools and when to use them | Admin AI as a code-review verifier |
| 2026-12-12 | 1.5 | `planning.goal_decomposition` v1.3.5: staged planning sections (PLANNING IN STAGES, RESULTS OF THE FIRST STAGE), ported from the unreleased v1.2.7; off = same text as v1.3.4 | PAI-ORCH-018 |
| 2026-12-22 | 1.6 | Registry, `PromptRegistryConfig` and the generic shrink engine moved to the standalone `pai-prompts` package; startup checks use `PromptRegistry.undeclared_variables` | [PAI-FND-009](pai_prompts_package.md) |
