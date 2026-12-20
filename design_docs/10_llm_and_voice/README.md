# 10 LLM, voice and media

| Field | Value |
|---|---|
| Document ID | PAI-LLM-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`: **265 passed in 31.84 s**, no skips, no live services) |

## Responsibilities

Gives every part of PAI one way to call a model (router, providers, retries, streaming, per-role model choice, reasoning effort),
knows which models exist and what they cost (registry), counts tokens and money per user and refuses calls past a monthly limit,
runs the realtime voice conversation, lets the assistant look at an image, and generates images, speech and video on request.

It does **not** decide when a model is called (planner and orchestrator, [01 Orchestration](../01_orchestration/README.md)), authorize
or confirm actions (security), or own the prompts (`prompts/`).

## Packages

| Package / file | Role |
|---|---|
| `src/pai/llm/` | `LLMRouter`, six providers, `CostTracker`, `UsageGuard`, `guarded_call`, prompt breakdown |
| `src/pai/config/model_registry.py`, `config/models.yaml` | model capabilities and prices, startup checks, admin table |
| `src/pai/voice/` (+ `README.md`) | `VoiceSession`, `VoiceService`, VAD, chunker, STT/TTS providers; route `src/pai/api/routes/voice.py` |
| `src/pai/vision/` (+ `README.md`) | built-in `image.describe` |
| `src/pai/generation/` | `GenerationService`; capabilities live in `src/pai/documents/ai_tools.py` |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [llm_router_and_providers.md](llm_router_and_providers.md) | PAI-LLM-001 | Router, providers, streaming, reasoning, guarded calls | Approved (as built) | Verified (no Anthropic provider exists) |
| [model_registry_and_pricing.md](model_registry_and_pricing.md) | PAI-LLM-002 | `models.yaml`, checks, price order | Approved (as built) | Verified |
| [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md) | PAI-LLM-003 | Ledger, per-user month, `UsageGuard`, credits | Approved (as built) | Partially Implemented (LLM calls verified; voice STT/TTS not attributed or limited) |
| [voice_pipeline.md](voice_pipeline.md) | PAI-LLM-004 | `WS /voice/stream`, turn flow, barge-in, providers, security claims | Approved (as built) | Verified against fakes; live providers not run |
| [vision_image_describe.md](vision_image_describe.md) | PAI-LLM-005 | `image.describe` | Approved (as built) | Verified against fakes |
| [media_generation.md](media_generation.md) | PAI-LLM-006 | image / speech / video generation | Approved (as built) | Verified against fakes |
| [camera_awareness_plan.md](camera_awareness_plan.md) | PAI-LLM-007 | Hybrid camera awareness plan (moved from `docs/`) | Proposed | Not audited |
| [token_budget_and_context_guard.md](token_budget_and_context_guard.md) | PAI-LLM-009 | Per-route context window, prompt + output budget in `LLMRouter`, `PromptTooLarge` | Approved | Implemented (admin Traces highlight pending) |
| [llm_providers_and_routes.md](llm_providers_and_routes.md) | PAI-LLM-011 | `llm_providers` (many named connections, local and hosted) and `llm_routes` (every model call on a catalogue route with its own provider + model) | Approved | Implemented |
| [fast_planning_defaults.md](fast_planning_defaults.md) | PAI-LLM-012 | Planner model, reasoning off on every planning route, cache-friendly prompt layout (v1.3.19), retrieval kept off: a plan in about 2 s | Approved | Implemented |
| [reasoning_levels.md](reasoning_levels.md) | PAI-LLM-010 | Per-role reasoning level (none/minimal/low/medium/high) for gateways and local servers; planner thinks, chat does not | Approved | Implemented |
| [llm_robustness_audit.md](llm_robustness_audit.md) | PAI-LLM-008 | Usage-limit race, stream cost loss, provider error paths, key echo, voice limit/confirmation, generation cost | Approved (audit record) | Verified against a localhost fake; limit race (High) open |

## Related ADRs

None for this module yet. Candidates: add or drop the Anthropic provider; whether limits must cover speech and generation cost.

## CLAUDE.md claims checked

| Claim | Result | Where |
|---|---|---|
| LLM providers are OpenAI / Gemini / Anthropic | Contradicted (openai, gemini, openrouter, airouter, kimi, local; no Anthropic) | [PAI-LLM-001](llm_router_and_providers.md) |
| Per-user attribution, UTC month, ledger survives restarts, account limit beats default, enforced in `LLMRouter`, `/chat` checks first, slash commands exempt | Confirmed | [PAI-LLM-003](usage_limits_and_cost_tracking.md) |
| "chat, voice and agents are all covered" by limits | Partly contradicted: LLM tokens yes, speech STT/TTS cost no | [PAI-LLM-003](usage_limits_and_cost_tracking.md) |
| `StreamingSanitizer` never bypassed for streamed replies | Confirmed for chat and voice replies (`orchestrator.py:963-969,1210,1226`); the admin LLM test endpoint streams raw text to an admin by design | [PAI-LLM-004](voice_pipeline.md) |
| Voice has its own origin and never accepts spoken confirmation | Confirmed (`orchestrator.py:464-465`, `origin_policy.py:21`, prompt v1.7.0:51-52); no test pins it | [PAI-LLM-004](voice_pipeline.md) |
| Registry feeds cost, startup check and admin table; `llm_pricing` wins | Confirmed | [PAI-LLM-002](model_registry_and_pricing.md) |
| Generation asks first, checks limit, records metered cost, sniffs type, caps size | Confirmed (never-overwrite is in the document store, not audited) | [PAI-LLM-006](media_generation.md) |
| Reload covers `llm_provider`, `llm_routes`, `llm_pricing`, `models_file`, `voice`, credits, history | Confirmed, plus `llm_reasoning`, `web_search`, `maps`, `generation` (`config/reload.py:26-34`); CLAUDE.md omits the last three | [PAI-LLM-002](model_registry_and_pricing.md) |

## Gaps and issues found (2026-12-11)

To be registered in [ISSUES.md](../ISSUES.md) by the index owner.

| Type | Severity | Finding | Where |
|---|---|---|---|
| mismatch | Medium | CLAUDE.md names Anthropic as a provider; none exists | `common/enums/llm.py:4-11`, `llm/provider.py:1521` |
| mismatch | Medium | Voice STT/TTS (and generation outside `orchestrator.run`) are not attributed to a user and never checked against the limit, although CLAUDE.md says voice is covered | `voice/providers/airouter.py:53,121`, `llm/cost.py` `record` |
| gap | Low | `llm_cost.track: false` silently disables every usage limit | `llm/limits.py` `check`, `app_context.py:188-190` |
| gap | Low | A usage limit reached during a voice turn is spoken as a generic error, not the plain limit message (needs verification) | `voice/runner.py:71-74` |
| gap | Low | No test pins `Origin.VOICE` to approval-required | `tests/voice` |
| doc | Low | `voice/README.md` names chat.reply v1.2.0; current is v1.7.0 | `src/pai/voice/README.md`, `prompts/chat/reply/_meta.yaml` |
| gap | Low | Video poll timeout may exceed the capability timeout (3600 vs 900 s) | `config/models/generation.py`, `documents/ai_tools.py:204` |
| gap | Low | Generated-image result URL host is not restricted | `generation/service.py` `_download` |
| debt | Low | Roles can only differ by model, not provider (`register_route` is always called with the default provider); `register_provider` unused | `app_context.py:203-204` |

## What was NOT audited

Provider wire formats against live services (OpenAI, Gemini, Kimi, OpenRouter, AIRouter), the local-model download code in
`voice/providers/local_models.py`, Vosk/Piper/eSpeak engines beyond their test files, `GET /system/*` admin route internals,
the frontend voice client, the document store's no-overwrite rule, and embeddings. Frontend tests were not run.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited: six feature documents, tests run, claims checked |
