# Media Generation (image, speech, video)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-006 |
| Title | `GenerationService` behind `document.generate_image|audio|video` |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified against fake HTTP (no real provider called) |
| Owner | Generation |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md), [model_registry_and_pricing.md](model_registry_and_pricing.md), documents family (module 12) |
| Related ADRs | none yet |
| Implementation References | `src/pai/generation/service.py`, `src/pai/config/models/generation.py`, `src/pai/documents/ai_tools.py:186-204`, `src/pai/app_context.py:449-451`, `src/pai/config/reload.py` (group `generation`) |

## 2. Problem Statement

Let the assistant create an image, spoken audio or a short video on request and save it as a document, with the user asked first, the cost counted,
the usage limit respected and the vendor API key never exposed.

## 3. Current Implementation

- Providers are chosen **per kind** (`image`, `audio`, `video`: each has `enabled`, `provider` openai|gemini, `model`, price): OpenAI-compatible images / audio-speech / videos API
  or Gemini (Imagen or native image, speech wrapped as WAV, Veo). Defaults in `DEFAULTS`. Keys: `GENERATION__API_KEY`, `GENERATION__GEMINI_API_KEY`; the LLM key is reused only when the LLM
  provider is the same company and the endpoint is that company's default (`build_key`, `build_gemini_key`; tested in `test_the_llm_key_is_only_reused_for_the_default_openai_endpoint`).
- Each call: `_enabled(kind)` (switched on, key present) -> `UsageGuard.check` (`_before`; the exception is turned into a plain `GenerationError`) -> prompt cut to `max_prompt_chars` ->
  request through `_request` (traced span with host and path only, redirects off, errors reduced to safe messages) -> size cap (`max_output_mb`, at most 24) -> the result type is
  **sniffed from bytes** (png/jpeg/webp, mp4/webm; audio by declared format) -> `cost_tracker.record_metered(provider="generation", route="generate_<kind>", units, unit, cost_usd)`.
- Video is a polled job bounded by `video.poll_timeout_seconds` (default 600); a timeout message says it may still finish at the provider.
- Result handling is in `documents/ai_tools.py`: saved as a document, never overwriting; the three capabilities all pass a confirmation reason, so they **ask first every time** ("sends the description to an outside AI service and may cost money").
- `health()` returns one `ProviderHealth` per kind without calling the service; shown at `GET /admin/providers`. `reconfigure(cfg)` applies reloaded settings (group `generation`).
- Prices are config values (`cost_per_image_usd`, `cost_per_1k_chars_usd`, `cost_per_second_usd`); `null` = counted, cost unknown (so it cannot count toward a limit).

## 4. Implementation Status

Implemented; **Verified** with fakes: `tests/generation/test_generation.py` (13 tests: base64 and URL image results and costs, plain errors that never leak the key, key reuse rule, speech, video polling and failures,
reconfigure, Gemini image/speech/video, provider contract, voice health rows) passed in the 265-test run
(`.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`). CLAUDE.md claim "ASK FIRST every time, check the usage limit, record metered cost, verify type from bytes, cap size, never overwrite": confirmed for ask-first
(`ai_tools.py:191,197,203-204`), limit check (`service.py:140-145`), metered cost (`service.py:_record`), sniffing (`sniff_image`, `sniff_video`) and cap (`_cap`); "never overwriting" lives in the document store (not audited here).

## 5. Known Limitations

- Generation prices are not in `models.yaml` ([model_registry_and_pricing.md](model_registry_and_pricing.md)).
- `video.poll_timeout_seconds` may be configured up to 3600 while the capability's own timeout is 900 s (`ai_tools.py:204`), so a long render can be cut by the task timeout first. Not run; derived from the two values.
- An image result URL is fetched if it is `https://`, with redirects off and a size cap (`_download`). The host is not restricted to the provider, but it must resolve to public addresses only (`check_url`) and the download connects to the address that was checked (`websearch.fetch.pinned_client`, ISS-0437: no DNS rebinding). With an injected client (tests only) the cap is applied after the full read.
- Cost recording uses `current_user` implicitly (`_record` passes no `user_id`), so it is attributed only when called inside `orchestrator.run`.

## 6. Tests

`tests/generation/test_generation.py` (all passed). No live provider.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |

## 8. Deep audit 2026-12-11

Full results: [llm_robustness_audit.md](llm_robustness_audit.md) section 5. ISS-0087 CONFIRMED by reading both halves: `poll_timeout_seconds` may be 3600 while the capability timeout is 900, and `_download` fetches any `https://` URL named in the provider response without an address check (blind SSRF if `generation.base_url` is a hostile or custom provider; no redirects, size capped). Default prices are all `null` (`config.yaml:572-574`), so generation cost is unknown, never counts toward a user's month and cannot reach a limit; `_record` ignores its `user_id` argument. Not run against a real provider.

## Change 2026-12-22 (low-severity batch)

ISS-0087: the `document.generate_video` capability timeout is derived from the video job budget; generated-image download checks the host resolves to public addresses only. Tests: `tests/generation/test_generation.py`.
