# Model Registry and Pricing

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-002 |
| Title | `config/models.yaml`, registry checks, price resolution order |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (tests run 2026-12-11) |
| Owner | LLM layer |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [llm_router_and_providers.md](llm_router_and_providers.md), [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md), [voice_pipeline.md](voice_pipeline.md), [media_generation.md](media_generation.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/config/model_registry.py`, `config/models.yaml`, `src/pai/app_context.py:175-190`, `src/pai/config/reload.py:63-84`, `GET /system/models` (`src/pai/api/routes/system.py:160`), `src/pai/config/strict.py:170-204` |

## 2. Problem Statement

One place must say which models exist, what each can do (tools, reasoning, vision, context) and what it costs, so cost tracking,
voice cost, startup checks and the admin table agree, and a typo in a price is not silently ignored.

## 3. Current Implementation

- `load_registry(path)`: a missing file gives an **empty registry with a warning** (the server still starts, costs fall back to
  what the provider reports); a malformed file raises `ModelRegistryError` listing every problem. `parse_registry` accepts the
  flat layout (`llm[]`, `embeddings[]`, `decision[]`, `speech.stt[]`, `speech.tts[]`) and two older ones (`llm.chat[]`,
  `models.embeddings[]`); sizes like `33K`/`1.1M` and `enabled`/`disabled` flags are parsed.
- Current file: 24 LLM, 3 embedding, 1 decision, 5 STT and 3 TTS entries; every LLM entry has a price; 3 have `vision`, 1 has
  `tool_use: disabled` (loaded and counted with the registry module on 2026-12-11).
- Price resolution for an LLM call (`app_context.py:178`, `PriceBook`, `LLMProvider._account`): `llm_pricing` in config (per model)
  beats `models.yaml`; else the provider-wide `cost_per_million_input/output` of the provider config; else the cost the gateway
  reported (`usage.provider_cost_usd`); else unknown (`None`, never a made-up 0).
- Voice prices: `voice.speech_to_text.airouter.cost_per_minute_usd` and `voice.text_to_speech.airouter.cost_per_1k_chars_usd` that are `null` are filled from `speech.stt[].per_minute_cost` / `speech.tts[].per_1k_chars_cost`
  at startup and on reload (`app_context.py:180-183`, `reload.py:83-84`). The older TTS key `per_1m_chars_cost` is converted.
- `check_configured(registry, roles, stt=, tts=, reasoning=)` returns human-readable problems: model not in the file, planner or
  agent model with `tool_use` false, vision role with `vision` false, no price, a `llm_reasoning` effort the model does not accept,
  STT/TTS without price. They are **logged as warnings at startup, never fatal**.
- `registry_report` feeds the admin "Models & prices" table (`GET /system/models`, models sorted cheapest first).
- `pai-validate-config` loads the file too (`config/strict.py:204`).

## 4. Implementation Status

Implemented. **Verified**: `tests/llm/test_model_registry.py` passed within the 265-test run of 2026-12-11
(`.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`).

CLAUDE.md claims checked: registry keys and feed into LLM and voice cost, startup check and admin table (confirmed above);
"`llm_pricing` overrides" (confirmed, `{**registry.llm_pricing(), **config.llm_pricing}`); "A model missing from the file still
works" (confirmed: `check_configured` only reports). `check_configured` reads **only** the default model and `llm_routes` roles.

## 5. Known Limitations

- Generation prices (`cost_per_image_usd`, `cost_per_1k_chars_usd`, `cost_per_second_usd`) live in `generation:` config, **not**
  in the registry ([media_generation.md](media_generation.md)); embeddings priced in the registry are not billed by anything audited here.
- `models.yaml` STT entries carry `per_hour_cost`, which the model ignores (only `per_minute_cost` is a field).
- Registry facts are declared, not discovered: nothing verifies a model really takes images or tools.

## 6. Tests and Validation

`tests/llm/test_model_registry.py`, `test_reasoning_route.py` (see run in [llm_router_and_providers.md](llm_router_and_providers.md) section 6).

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-14 | 1.1 | `llm_reasoning` is a typed per-role level; a local model accepts any level (see [PAI-LLM-010](reasoning_levels.md)) | Reasoning levels per role |
