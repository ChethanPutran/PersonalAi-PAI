# LLM Router and Providers

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-001 |
| Title | LLMRouter, provider implementations, streaming, reasoning effort, guarded calls on untrusted data |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (tests run 2026-12-11, section 6) |
| Owner | LLM layer |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [model_registry_and_pricing.md](model_registry_and_pricing.md), [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md), [vision_image_describe.md](vision_image_describe.md), [capability_routing.md](../01_orchestration/capability_routing.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/llm/router.py`, `provider.py`, `models.py`, `breakdown.py`, `guarded_call.py`, `src/pai/common/enums/llm.py`, `src/pai/config/models/llm.py`, wiring in `src/pai/app_context.py:175-205` |

## 2. Problem Statement

Everything in PAI that needs a model (planner, chat reply, agents, vision, admin AI, capability selection, document tools)
must reach one of several vendors through one interface, with per-role model choice, retries, token and cost accounting,
traces and a per-user limit, without each caller knowing the vendor.

## 3. Current Implementation

### 3.1 Router (`LLMRouter`)

- One router per process (built in `app_context.py`). Since 2026-12-16 ([PAI-LLM-011](llm_providers_and_routes.md)) it holds
  **one provider instance per configured provider id** (`llm_providers`) and every route of the catalogue (`LLMRouteName`,
  `llm_routes`) names a provider id and a model, so routes differ by vendor as well as by model. Kind-specific request fields
  look up the kind behind the id (`kind_of`). The old one-provider constructor (`default_config=`) remains for tests.
- Routes: the catalogue in `pai/llm/routes.py`. A catalogue route the router was not given resolves to the default route;
  any other unknown name raises `ValueError` (`resolve_route`).
- Entry points: `generate(messages, ...)`, `generate_request(LLMRequest)` (keeps the caller's model/temperature/extra),
  `stream_request(LLMRequest)` (async generator of `LLMStreamChunk`), `complete(prompt)` (wraps `generate`), `health_check`.
  Each starts with `_enforce_usage_limit()` (see [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md)); `complete`
  inherits it through `generate`.
- `_route_scope` sets two context variables (`current_route`, `current_breakdown`) only around the provider call, never across a
  `yield` into a consumer's context. `stream_request` records its span itself with `record_span` when the stream ends and uses
  `contextlib.aclosing` so a barge-in or a client that left closes the upstream connection at once.
- `reconfigure(...)` swaps provider, routes, prices and reasoning in the running router. Anything that can fail (building the
  provider needs its key) happens before the swap, so a bad config leaves the router as it was; old providers are closed after a
  grace period (default 60 s). Driven by `POST /system/reload` (group `llm` in `config/reload.py` `LIVE_GROUPS`).
- Reasoning effort: `set_reasoning(effort_by_role, supported)` adds `reasoning_effort` to a request only when the provider is
  `airouter` (`_REASONING_PROVIDERS`), the caller set none, and `models.yaml` lists the value for that model.

### 3.2 Providers (`provider.py`, `LLM_PROVIDER_CLASSES`)

| Name (`LLMProviderName`) | Class | Transport | Notes |
|---|---|---|---|
| `openai` | `OpenAIProvider` | OpenAI SDK | streaming supported |
| `gemini` | `GeminiProvider` | Google SDK | system text split from body; finish reasons mapped |
| `openrouter` | `OpenRouterProvider` | httpx + SSE | base for the next two |
| `airouter` | `AIRouterProvider` | OpenRouter-style, `https://api.airouter.in/v1` | the one in `config/config.yaml`; takes `reasoning_effort` |
| `local` | `LocalProvider` | OpenAI-compatible local server (vLLM, Ollama) | no key required (`requires_api_key = False`) |
| `kimi` | `KimiProvider` | httpx | own generate/stream |

There is **no Anthropic provider** (see section 5, issue table in the module README).

Shared in `LLMProvider`: key check at construction (`LLMConfigurationError`), `_validate_request` (empty messages fail locally),
retry with backoff (`_retry_with_backoff`; transient and permanent marker lists decide; 401/403/400/404/quota are never retried,
`max_retries: 0` means one attempt), a streaming engine (`_stream_events`) that retries only until the first event is received
(after that nothing is replayed), a cached health check, `_trace_llm` (one choke point for tracing and cost) and `_account`
(prices one finished call exactly once, never raises). `LLMModel._missing_` accepts any non-empty model id as a dynamic member,
because gateways serve models that change weekly (`common/enums/llm.py`).

Images: `LLMMessage.images` (`ImagePart`, user messages only) are sent as `data:` URL parts by OpenAI-compatible providers
and as inline parts by Gemini ([vision_image_describe.md](vision_image_describe.md)).

### 3.3 Guarded calls on untrusted data (`guarded_call.py`)

`ask_about_untrusted(llm, guard, system=, heading=, instruction=, tag=, data=, images=, route=)` is the one way a built-in asks a
model about untrusted content (page, file, picture): the data is cut to a limit, our `<<<BEGIN_<TAG>>>` / `<<<END_<TAG>>>`
markers inside it are escaped, and the answer goes through `PromptGuard.sanitize_response` unless it is empty (an empty string
would come back as a canned reply). Users: `text.summarize`, `document.summarize`/`ask`, `image.describe`.

### 3.4 Prompt breakdown (`breakdown.py`)

Providers report one prompt-token total; the split per part (system, capabilities, history, memory, user, tool data) is an
estimate (about 4 characters per token) scaled to sum to the provider's real `prompt_tokens`. The total is exact, the shares are not.

## 4. Implementation Status

| Component | Status | Evidence |
|---|---|---|
| Router, routing, reconfigure, reasoning | Implemented, Verified | `tests/llm/test_reasoning_route.py`, `test_llm_streaming.py`, run in section 6 |
| OpenAI, Gemini, OpenRouter, AIRouter, Kimi, Local | Implemented; only AIRouter and Local have dedicated test files | `tests/llm/test_airouter_provider.py`, `test_local_provider.py`; OpenAI, Gemini and Kimi are not exercised against a live service (and have no dedicated test file) |
| Guarded call helper | Implemented, Verified | `tests/llm/test_guarded_call.py` |
| Anthropic provider (named in CLAUDE.md) | **Not Started** | no class, enum member or factory entry |

CLAUDE.md claim check: "LLM: OpenAI / Gemini / Anthropic (router selects)" is **contradicted**: `LLMProviderName` has
openai, gemini, openrouter, airouter, kimi, local (`src/pai/common/enums/llm.py:4-11`); `create_provider` raises
`LLMConfigurationError` for anything else (`provider.py:1521-1532`). Only a comment mentions "Anthropic phrasing".

## 5. Known Limitations

- One vendor at a time: routes cannot point at a different provider through config (`app_context.py:203-204`).
- Transient/permanent error classification is by substring of the message (`_TRANSIENT_MARKERS`): a message that contains
  "connection" or "timeout" is retried; fragile but documented in the source.
- A failed call on a provider with no price and no reported cost is recorded as unpriced (cost unknown), which matters for limits.
- Retry covers opening the stream and the first event only.

## 6. Tests and Validation

Run 2026-12-11: `.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`:
**265 passed in 31.84 s**. Relevant files: `tests/llm/test_airouter_provider.py`, `test_llm_streaming.py`, `test_local_provider.py`,
`test_reasoning_route.py`, `test_guarded_call.py`, `test_llm_breakdown_credits.py`. No live provider was called.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-16 | 1.1 | Several providers by id, every call on a catalogue route ([PAI-LLM-011](llm_providers_and_routes.md)) | A provider-kind switch kept the local base URL and sent hosted model names to vLLM (ISS-0361) |

## 8. Deep audit 2026-12-11

Full results: [llm_robustness_audit.md](llm_robustness_audit.md) (PAI-LLM-008). Provider error and timeout paths were run against a `127.0.0.1` fake: 429 is retried with backoff (3 attempts, 4.5 s); a 401 is not retried; a 503 whose body contains `not found` is NOT retried (substring classification, `provider.py:70-95,218`); a stream fed only keep-alive comments outlives a 1 s client timeout (no overall deadline); a 401 body that echoes the key puts the key into the exception message, the trace error and the span error (the headers themselves are never logged). `retry_backoff` is a dead config field. ISS-0079 stays CONFIRMED (no Anthropic provider). Status stays Verified for the paths tested, with these open items.
