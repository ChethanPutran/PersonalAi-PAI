# Usage Limits and Cost Tracking

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-003 |
| Title | `CostTracker` ledger, per-user monthly totals, `UsageGuard` limits, credits |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (LLM token calls: Verified; voice STT/TTS and non-token usage are not attributed to a user or limited, section 5) |
| Owner | LLM layer |
| Created / Updated | 2026-12-11 / 2026-12-23 |
| Version | 1.1 |
| Related Documents | [llm_router_and_providers.md](llm_router_and_providers.md), [model_registry_and_pricing.md](model_registry_and_pricing.md), [voice_pipeline.md](voice_pipeline.md), [media_generation.md](media_generation.md), [react_agent_runtime.md](../11_agents_and_automation/react_agent_runtime.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/llm/cost.py`, `src/pai/llm/limits.py`, `src/pai/llm/router.py:257-263`, `src/pai/app_context.py:196-201`, `src/pai/orchestration/orchestrator.py:404-412`, `src/pai/api/routes/chat.py:255-270,307`, `src/pai/api/routes/account.py:196`, `src/pai/api/routes/system.py:125,263,276`, `src/pai/agent/runtime.py:227,241` |

## 2. Problem Statement

An operator must see what each model call costs, give each account a monthly spending cap, and have chat, voice and agents all stop
at the cap, without a missing price being invented as a zero.

## 3. Current Implementation

### 3.1 Recording (`CostTracker`)

- Every provider call ends in `LLMProvider._account`, which prices it (see [model_registry_and_pricing.md](model_registry_and_pricing.md))
  and calls `CostTracker.record(...)`. A `UsageRecord` carries provider, model, route, tokens, cost, cost source (`configured` |
  `provider` | none), the prompt breakdown, trace id, optional metered `units`/`unit` and `user_id`.
- `user_id` is `current_user.get()` at record time (`cost.py` `record`); the context variable is set where a user's work enters:
  `TaskOrchestrator.run` (`orchestrator.py:408`, reset in `finally`), the agent supervisor (`agent/runtime.py:227`), the admin tester
  and the admin AI. `None` = system work: counted globally, never limited.
- Totals: overall, per provider/model/route, per minute buckets (for the admin series), per prompt section, and **per user per UTC
  calendar month** (`month_key`, `user_usage`). Calls with unknown price add tokens, `unpriced_calls` + 1 and no cost.
- Optional JSONL ledger (`llm_cost.ledger_path`, default `./data/llm_usage.jsonl`) is appended per call and replayed at start, so
  totals survive restarts; unreadable lines are skipped; a write failure turns the ledger off with one warning and never fails a call.
- Credits (`initial_credits_usd` or an admin-set balance in `credits_path`): informational remaining balance, **never blocks**.
- Non-token usage: `record_metered(provider, model, route, units, unit, cost_usd)` (voice seconds/characters, generation images,
  characters, seconds) is stored as one call with 0 tokens.

### 3.2 Limiting (`UsageGuard`)

- Limit source: `users.usage_limit_usd` (read through the session factory, cached 30 s, `invalidate()` after an admin change),
  else `llm_cost.default_user_limit_usd`, else unlimited. **Account limit beats the default** (`limit_for`, `limits.py:55-61`).
- `check(user_id)` raises `UsageLimitExceeded` when `used >= limit` (inclusive boundary; a limit of 0 blocks, tested). It returns
  immediately when there is no tracker.
- `LLMRouter._enforce_usage_limit` calls it at the top of `generate`, `generate_request` and `stream_request` when `current_user` is
  set (`router.py:257-263`). The guard is attached in `app_context.py:199-201` and shared with the orchestrator, account and system routes.
- Chat: `POST /chat` checks first and answers with a plain failed message, unless the text is a slash command (`chat.py:255-270`);
  a limit reached mid-run is caught at `chat.py:307`. Agents: `UsageLimitExceeded` ends the run as `failed: usage_limit_reached`
  (`agent/runtime.py:241`), and the push notification says the monthly limit was reached.
- Generation checks the guard before each call ([media_generation.md](media_generation.md)); OCR (`documents/ocr.py:128`) recognises the exception by name.
- Surfaces: `GET /account/usage` (own), `GET /system/users/usage` (admin), `PUT /system/users/{id}/usage-limit` (admin), `/usage` slash command.

## 4. Implementation Status and CLAUDE.md Claims

| CLAUDE.md claim | Result | Evidence |
|---|---|---|
| Every LLM call is attributed to the user who caused it; totals per calendar month (UTC), survive restarts via the ledger | Confirmed | `cost.py` `record`, `month_key`, `_load_ledger`; `tests/llm/test_cost_per_user.py` |
| Admin sets monthly USD limit, null = clear, stored in `users.usage_limit_usd` | Confirmed | `limits.py:46-53`, `system.py:276` |
| `default_user_limit_usd` is the fallback; account limit beats it | Confirmed | `limits.py:55-61`; `tests/llm/test_usage_limit.py::test_account_limit_beats_the_default_and_the_boundary_is_inclusive` |
| Enforced in `LLMRouter`; refused once used >= limit | Confirmed | `router.py:257-263`, `limits.py:81-89` |
| "so chat, voice and agents are all covered" | **Partly contradicted**: covered for LLM token calls only. Voice speech-to-text and text-to-speech are recorded with `record_metered` outside any `current_user` scope, so they carry no `user_id`, add nothing to a user's month and never call the guard | `voice/session.py` has no `current_user`; `llm/cost.py` `record` uses `user_id or current_user.get()`; STT/TTS record at `voice/providers/airouter.py:53,121` |
| `/chat` checks first, slash commands keep working | Confirmed | `chat.py:258-262` |
| Calls with no user are never limited; unpriced calls cost nothing | Confirmed | `router.py:259-262`, `cost.py` `_Totals.add` |

Status: LLM limiting Implemented and Verified (`tests/llm/test_usage_limit.py`, `test_cost_per_user.py`, `test_llm_cost.py` all
within the 265-test run: `.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`).
Voice-speech attribution and limiting: Not Started.

## 5. Known Limitations

- The check is made before the call and the cost added after it, so concurrent or long calls can overshoot a limit by the cost of what was already in flight.
- `llm_cost.track: false` creates no `CostTracker`; `UsageGuard.check` then returns at once, so **all limits are silently off**.
- Limits and totals are per UTC month and held in memory from the ledger: a deleted or truncated ledger file resets everyone's usage.
- Voice STT/TTS and generation cost reach `record_metered` without an explicit `user_id` (generation gets it only because tool calls
  run inside `orchestrator.run`).
- A limit hit during a voice turn is raised inside `orchestrator.run`; `OrchestratorTurnRunner.run_turn` catches `Exception` and
  speaks "something went wrong" (`voice/runner.py:71-74`), not the plain limit message that chat shows. Marked needs verification (not run end to end).
- Calls with an unknown price cannot be limited at all (by design, documented in `limits.py`).

## 6. Tests and Validation

`tests/llm/test_usage_limit.py` (6 tests: unlimited, account vs default and boundary, zero limit, invalidate, no tracker, router
refuses user but not system work), `test_cost_per_user.py` (month helpers, per-user, unpriced, context variable, restart, old ledger,
orchestrator attribution and reset), `test_llm_cost.py`, `test_llm_breakdown_credits.py`. Result: 265 passed (whole run above).

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-23 | 1.1 | Credits in a currency: `llm_cost.currency` (ISO 4217, default USD) and `llm_cost.usd_exchange_rate` (units per 1 USD, fixed), reloadable (group `credits`, `CostTracker.set_currency`), returned in the credits summary. The Usage page shows and takes the balance in that currency (`format.fmtMoney`, `parseAmount`) and sends `balance_usd = amount / rate`; the input is a decimal text field, not `type=number step=0.01` | ISS-0419: the balance field refused most decimals (the number field's step marked them invalid) and only showed USD. Tests: `tests/admin/js/credits_currency.test.mjs`, `tests/llm/test_llm_breakdown_credits.py`, `tests/admin/test_reload.py` |

## 8. Deep audit 2026-12-11

Full results: [llm_robustness_audit.md](llm_robustness_audit.md) (PAI-LLM-008).

- **Race (High)**: `UsageGuard.check` is a pre-call comparison of recorded spend with the limit. Against a localhost fake provider (0.20 USD per call, limit 0.50 USD) 10 and 40 concurrent calls all passed the check and spent 2.00 and 8.00 USD. The "refused once used >= limit" statement holds only for sequential calls.
- Streams closed early (barge-in, disconnect) record no usage (usage arrives only in the final chunk): 0 calls, 0.00 USD recorded for a cut stream.
- Attribution works for plain and streamed calls made under `orchestrator.run` or agent supervision (alice: 2 calls, 0.40 USD).
- ISS-0083 CONFIRMED by reading (`limits.py:85`); ISS-0080 CONFIRMED by reading (voice STT/TTS unattributed, never limited); generation costs default to `null` and so cannot be limited.
- Implementation status: LLM token path Implemented but the limit is advisory under concurrency; downgrade from "Verified" for the claim "refused once used >= limit".

## 9. Change 2026-12-22 (branch fix/issues-llm-usage)

- ISS-0172: `UsageGuard.reserve(user, amount_usd)` holds the call's own worst-case cost (`LLMRouter._worst_case_cost`: estimated prompt tokens at 3 chars/token x input price + `max_tokens` x output price; fixed `reserve_usd` when the model is unpriced). A call is still admitted while used + held < limit, so the overshoot is at most ONE call's worst case. Generation holds its configured price (`GenerationService._guarded`). Tests: `tests/llm/test_usage_limit.py`, `tests/generation/test_generation.py`.
- ISS-0176: an unpriced generation call is refused for a user who has a limit (it cannot be counted); unlimited users are unaffected. Prices stay `null` by default (owner sets them in Settings). Generation cost is now recorded under the calling user (`record_metered(user_id=)`).
- ISS-0080: `VoiceSession.start` sets `current_user`, so STT/TTS `record_metered` carries the user; `_start_turn` checks `UsageGuard` and answers an `usage_limit_exceeded` error event instead of running the turn. Not covered: the STT of the utterance that is then refused is already spent (one utterance per refusal). Test: `tests/voice/test_session.py`.

## Change 2026-12-22 (low-severity batch)

ISS-0083: a startup warning is logged when `llm_cost.track` is false, because limits cannot be enforced without the tracker.
