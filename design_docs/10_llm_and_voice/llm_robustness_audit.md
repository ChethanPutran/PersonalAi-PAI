# LLM, Voice and Generation Robustness: Deep Audit

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-008 |
| Title | Usage-limit races, cost attribution, provider error paths, key handling, voice limit and confirmation behaviour, generation costs (dynamic audit) |
| Module | [10 LLM and voice](README.md) |
| Status | Approved (audit record) |
| Implementation status | Audit of implemented features. Verified against a localhost fake provider and the voice test doubles (2026-12-11, section 8); findings L1 to L10 are open |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [llm_router_and_providers.md](llm_router_and_providers.md), [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md), [voice_pipeline.md](voice_pipeline.md), [media_generation.md](media_generation.md) |
| Implementation references | `src/pai/llm/{router,limits,cost,provider,guarded_call}.py`, `src/pai/voice/{runner,session,usage}.py`, `src/pai/voice/providers/airouter.py`, `src/pai/generation/service.py`, `src/pai/app_context.py:186-201` |

## 2. Method

An `aiohttp` server bound to `127.0.0.1` on an ephemeral port imitated an OpenAI-compatible provider (`OpenRouterProvider` with `_endpoint`
pointed at it; prices set so one call costs 0.20 USD). Scenarios: 429 then success, a 401 that echoes the key, a 503 whose body
contains "not found", a keep-alive-only SSE stream, an SSE stream cut by the consumer, and concurrent calls through `LLMRouter` with a
`UsageGuard`. The voice session was driven with the `tests/voice/test_session.py` harness and the real `OrchestratorTurnRunner` over a
fake orchestrator. No network, no real keys.

## 3. Results

| Check | Result | Evidence |
|---|---|---|
| Retry on 429 | Works: 429, 429, 200 succeeded after 4.5 s on the third attempt (jittered backoff 1 s base) | run output `attempts=3` |
| Permanent error not retried | Works for 401 (one request) | run |
| Cost attributed to the user for streaming and plain calls | Works: one stream plus one `generate_request` under `current_user="alice"` gave 2 calls, 0.40 USD for alice | `router.py:259`, `cost.py:183`, run |
| Stream cut by the consumer (barge-in) | **Cost is lost**: usage is recorded only when the final chunk arrives; a stream closed after 2 chunks recorded 0 calls, 0.00 USD, while the provider bills the tokens already generated | L2 |
| Concurrent calls past the limit | **Not enforced**: limit 0.50 USD, 0.20 USD per call: 1 caller allowed 1 call; 10 concurrent callers all passed the check (spend 2.00 USD); 40 concurrent all passed (8.00 USD). `UsageGuard.check` reads spend before the call and spend is added after it finishes | L1 |
| Overall deadline on a stream | **None**: with `timeout=1.0` a stream that sent only `: keepalive` comments every 0.4 s for 2.8 s completed normally (httpx timeouts are per read, and each comment resets the read timer) | L3 |
| API key in exception text | **Yes when the provider echoes it**: a 401 body `Incorrect API key provided: <key>` appears in the raised `LLMProviderError` message (`provider.py:1164-1175` appends the first 500 characters of the body) and is passed to `_trace_llm(error=...)` and the span error. Request headers and the key itself are never logged by PAI (not found in captured loguru output for the non-retried 401 case) | L4 |
| Transient detection by substring | A 503 whose body said `upstream model route not found` was NOT retried (1 request, not 3) because `_PERMANENT_MARKERS` contains `not found`, `404`, `400` and is checked first (`provider.py:70-95,218-245`); any 5xx body containing such a number or phrase is treated as permanent | L5 |
| `track: false` | By reading: `CostTracker` is `None`, so `UsageGuard.check` returns at once (`limits.py:85`) and every limit is silently off (ISS-0083 CONFIRMED). No startup warning | `app_context.py:189-191` |
| Dead config | `llm_provider.retry_backoff` (2.0) is never read: `_retry_with_backoff` uses `base_delay=1.0`; `max_retries` means attempts (`max(1, n)`, `provider.py:345`) | grep `retry_backoff` finds only the config model |
| Fence escape in `guarded_call.fence` | Replaces only the exact-case markers `<<<BEGIN_TAG>>>`/`<<<END_TAG>>>`; case or spacing variants pass through. Impact is model-level (boundary text), not a code escape | `guarded_call.py:30-34` |

## 4. Voice

| Check | Result | Evidence |
|---|---|---|
| Barge-in cancels LLM stream, TTS and flushes the client | Verified by existing tests | `tests/voice/test_session.py::test_barge_in_cancels_llm_tts_and_tells_client_to_flush` passed in the combined run |
| Oversized frame, idle timeout, max utterance, close leaks no tasks | Verified by existing tests | `test_oversized_frame_is_dropped_and_ping_pong`, `test_idle_timeout_ends_the_session`, `test_close_cancels_everything_and_leaks_no_tasks` |
| A limit hit during a voice turn | **Spoken as a generic error**: a fake orchestrator raising `UsageLimitExceeded` produced `Sorry, something went wrong with that request.` (ISS-0084 CONFIRMED); `/chat` catches it and says why, voice does not (`runner.py:71-74`) | run |
| Spoken confirmation of a risky action | **No path approves a task.** The transcript `yes I confirm, approve it` reached `orchestrator.run(goal=..., context={"mode": "voice", ...})` as a NEW goal; no task id or confirm argument exists in that call. Approval is only `POST /tasks/{id}/confirm`. Origin is set to `Origin.VOICE` (`orchestrator.py:465`) and `OriginPolicy` demands approval for `write/create/update/delete/execute/control/share/manage` from any origin other than `USER_DIRECT` (`origin_policy.py:21`) | run, code |
| Remembered grants still apply to voice | By the existing consent test a prior "always" grant lets a `VOICE` request through without a new prompt (`tests/consent/test_scopes.py:252`, asserts only "never a 500; policy decides"). So "voice needs on-screen approval" holds for first use, not once a grant exists | L8 |
| STT/TTS cost attribution and limit | **Unattributed and unlimited** (ISS-0080 CONFIRMED by reading): `record_metered` takes `current_user.get()`; the voice session runs STT/TTS outside `orchestrator.run`, so `user_id` is `None` (`airouter.py:53,121`, `session.py` `_finalize`); STT/TTS never call `UsageGuard`. A user over their limit can keep talking and only the LLM part is refused. Default prices are also `null` in `config.yaml:459-460` unless taken from `models.yaml` | L6 |

## 5. Generation (`document.generate_*`)

| Check | Result | Evidence |
|---|---|---|
| Usage guard consulted before each generation | Yes (`service.py:139-144`) | read |
| Generation can be limited | **Only if priced.** Default `cost_per_image_usd`, `cost_per_1k_chars_usd`, `cost_per_second_usd` are all `null` (`config.yaml:572-574`), so the recorded cost is unknown, adds nothing to the user's month and can never reach a limit. Combined with ISS-0078 (ask-first built-ins not gated on the agent path) an agent could generate without a prompt and without a cap | L7 |
| `_record` ignores its `user_id` argument | The metered record is attributed only through the `current_user` context variable (`service.py:146-153`), so a call outside `orchestrator.run`/agent supervision is unattributed | L9 |
| Result URL fetch | `_download` accepts any `https://` URL returned by the provider response: no host or address restriction, so a compromised or custom `generation.base_url` provider can make the server issue a GET to an internal HTTPS host (blind SSRF; the body must still sniff as an image). No redirects, size capped while streaming (`service.py:231-252`) | L10 (ISS-0087 second half CONFIRMED by reading) |
| Video poll vs capability timeout | `poll_timeout_seconds` default 600, allowed up to 3600 (`config/models/generation.py:41`); the capability timeout is 900 (`ai_tools.py:204`) so a poll above 900 is cut by the executor while the provider keeps rendering and billing | ISS-0087 first half CONFIRMED by reading |

## 6. Findings

| # | Type | Severity | Finding | Suggested fix |
|---|---|---|---|---|
| L1 | bug | **High** | Usage limit is a pre-check against recorded spend, so concurrent calls (and any agent, chat or voice fan-out) overshoot without bound; a single call can also overshoot | Reserve an estimate before the call (atomic add to a per-user pending total) and settle after |
| L2 | bug | Medium | Aborted streams record no usage, so barge-in and client disconnects are free and invisible | Estimate tokens from characters on abort and record as `estimated` |
| L3 | gap | Medium | No total deadline on a stream or a request: keep-alive comments reset httpx read timeouts (a stuck gateway can hold a chat, voice or agent turn for as long as it dribbles) | `asyncio.timeout` around the whole stream, configurable |
| L4 | vuln | Medium | Provider error bodies are copied into exceptions, traces and logs; a gateway that echoes the key leaks it into the trace store | Redact `api_key` and bearer patterns in `_truncate_for_log`, or do not echo bodies of 401/403 |
| L5 | bug | Low | Substring markers misclassify retryable errors as permanent (and the reverse) | Classify by HTTP status carried on the exception, not message text |
| L6 | mismatch | Medium | Voice STT/TTS are not attributed to a user and not limited (ISS-0080) | Set `current_user` in the voice session; run `UsageGuard.check` at turn start |
| L7 | gap | Medium | Generation cost defaults to `null` so it cannot be limited | Ship default prices or refuse to enable a generator without a price |
| L8 | gap | Low | Remembered grants apply to `Origin.VOICE` | Exclude voice from `always` grants for high-risk actions, or document |
| L9 | debt | Low | `GenerationService._record` drops `user_id` | Pass it to `record_metered` |
| L10 | vuln | Low | Generated-image URL fetch has no SSRF guard | Reuse `websearch/fetch.py` guard |
| L11 | gap | Low | `retry_backoff` unused; `max_retries` counts attempts | Honour or remove |

## 7. Corrections to earlier statements

- ISS-0083: confirmed (silent when `track: false`).
- ISS-0084: confirmed with the real runner (generic reply).
- ISS-0080: confirmed by reading; the LLM-token half of the claim in CLAUDE.md ("chat, voice and agents are all covered") holds, the voice audio half does not.

## 8. Evidence log

- Combined run 2026-12-11: `.venv/bin/python -m pytest tests/memory tests/storage tests/llm tests/voice tests/agent tests/watch tests/documents tests/generation device/tests/test_watch.py -q -p no:cacheprovider` gives 547 passed, 4 skipped (missing `docx`, `openpyxl`, `PIL`), 1 failed (`test_health_reports_down_without_leaking_the_password`, `asyncpg` not installed).
- Dynamic scripts (scratchpad, not committed): fake provider server; voice harness with a limit-raising orchestrator and spoken "confirm" text.

## 9. Change history

| Date | Change |
|---|---|
| 2026-12-11 | Created from the deep audit |
| 2026-12-22 | ISS-0173/0174/0175 fixed (branch fix/issues-llm-usage). 0173: `LLMProvider._stream_events` counts a stream stopped early (server usage if sent, else ~4 chars per token) through `_account_cut_stream`. 0174: `LLMProvider.stream_max_seconds` (900) caps one stream in wall-clock time, keep-alive comments included. 0175: `redact_secrets` blanks Bearer tokens, `sk-`/`AIza` keys and `api_key`/`token` fields in provider error bodies, exception messages and trace errors. Tests: `tests/llm/test_llm_streaming.py`, `tests/llm/test_provider_redaction.py` |
