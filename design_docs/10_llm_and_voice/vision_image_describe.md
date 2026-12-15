# Vision: `image.describe`

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-005 |
| Title | Image input to a model through the built-in `image.describe` capability |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified against a fake model (no real vision model called) |
| Owner | Vision |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [llm_router_and_providers.md](llm_router_and_providers.md) (guarded call, `ImagePart`), [model_registry_and_pricing.md](model_registry_and_pricing.md), `src/pai/vision/README.md` (linked, not copied), [computer_control_contract.md](../11_agents_and_automation/computer_control_contract.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/vision/plugin.py`, `src/pai/vision/handlers.py`, `src/pai/vision/images.py`, `src/pai/llm/models.py` (`ImagePart`, `IMAGE_TYPES`, `MAX_IMAGE_BYTES`), `provider._oa_message`, Gemini inline parts, `src/pai/llm/guarded_call.py` |

## 2. Problem Statement

Let the assistant look at a photo or screenshot that an earlier task produced (`camera.capture`, `screen.capture`) and answer a question about it,
without letting the picture's text steer the assistant and without sending pixels anywhere unasked.

## 3. Current Implementation

- `image.describe` (`vision/handlers.py`, declared in `vision/plugin.py`): parameters `image` (a file parameter, `x-pai-kind: file`) and optional `question` (cut to 1000 characters). Offered only
  when both the LLM router and the `ArtifactStore` exist (`build_vision_capabilities` returns `[]` otherwise); registered as `BuiltinPlugin(id="vision", prefixes=("image.",))`.
- Input handling: the artifact is fetched with `artifacts.get(user_id, id)` (owner-checked; another user's or an unknown id surfaces as `ValueError`), size
  must be at most `MAX_IMAGE_BYTES` (5 MiB), and the type is **sniffed from the bytes** (`images.sniff_image_type`: PNG, JPEG, GIF, WebP), never from a name.
- Model: route `vision` (`llm_routes.vision`; unset = default model). `_check_model` raises before anything is sent if `models.yaml` says that model has
  `vision: disabled`; a model absent from the registry is allowed. Startup also warns through `check_configured`.
- The call goes through `ask_about_untrusted` ([llm_router_and_providers.md](llm_router_and_providers.md) 3.3): system prompt tells the model that text inside the image is content to report,
  and the answer passes `PromptGuard.sanitize_response`. Usage limits and per-user cost apply like any call because it uses the router.
- `requires_confirmation=True` ("Send this image to the AI model so it can describe it"); its output is treated as untrusted by taint tracking (it is not on
  the trusted allow-list), per the package README.
- Wire: `LLMMessage.images` (user messages only, at most 4), `data:` URLs for OpenAI-compatible providers, inline parts for Gemini. Traces show `[image <type> N bytes]`, never pixels.

## 4. Implementation Status

Implemented; **Verified** with doubles: `tests/vision/test_image_describe.py` (17 tests) passed within the 265-test run
(`.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`). No real vision model, camera or staging transfer was exercised.
CLAUDE.md claim "`LLMMessage.images` carries pictures (user messages only); traces never contain the pixels": confirmed by the README's description and
the tracing placeholder; the pixel-free trace was not separately asserted in this audit.

## 5. Known Limitations

- The ask-first confirmation applies on the planner path; whether it is enforced when an agent calls `image.describe` through `execute_action` is **needs verification**
  (built-in capabilities skip `SecurityManager.authorize` in `execute_action`, `orchestrator.py:1399-1427`; confirmation for built-ins lives in `TaskManager`, see
  [agent_tools_and_safety.md](../11_agents_and_automation/agent_tools_and_safety.md)).
- The agent loop never receives screenshots as images: `computer.observe` screenshots are discarded by `format_observation`, so "Vision/OCR fallback" in `COMPUTER_CONTROL.md` is not implemented.
- Images in chat attachments are not supported (CLAUDE.md "Chat attachments").

## 6. Tests

`tests/vision/test_image_describe.py`; provider image encoding is covered by `tests/llm` files within the same run.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
