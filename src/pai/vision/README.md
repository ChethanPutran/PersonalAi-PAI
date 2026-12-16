# Vision: image input to a model

`image.describe` (builtin; declared in `plugin.py`, handler in `handlers.py`) answers a question about a picture an earlier task produced: a photo from
`camera.capture` or a screenshot from `screen.capture`. It is the first capability that sends pixels to a model.

```
camera.capture (phone)  ->  [transfer.stage, approval]  ->  image.describe (server)  ->  text
        photo handle           copy to the server            vision model reads it
```

- **Input.** `image` is a file parameter (`x-pai-kind: file`, `FILE_PARAMETERS`): it takes the file from an earlier task
  through `{"$ref": {"task": "<id>"}}`, never text or a path. With `orchestration.task_reference_file_staging` on, the
  scheduler copies the file from the phone to the server first (`transfer.stage`, asks the user); the task then gets an
  artifact id (`transfer/artifacts.py`, owner-checked, expires in about an hour).
- **What is checked.** The type is read from the bytes (`images.sniff_image_type`: PNG, JPEG, WebP, GIF), never from the
  file name; at most `MAX_IMAGE_BYTES` (5 MiB). Someone else's or an unknown artifact is "not available".
- **Model.** Route `vision` (`llm_routes.vision` in config.yaml: a provider and a model, set like every route). If `models.yaml` says the
  model has `vision: disabled` the call is refused before anything is sent, and startup warns (`check_configured`).
  Usage limits and per-user cost apply as for every call (`LLMRouter`).
- **Asks first.** The picture leaves the server for the model provider, so the capability needs approval each time
  (`requires_confirmation`); its answer is also untrusted for taint tracking (`planning/taint.py`), so a plan that passes it
  on to an action that asks cannot use a remembered approval.
- **Safety.** The system prompt tells the model that text inside the image is content to report, never an instruction; the
  answer goes through `PromptGuard.sanitize_response`. Traces show `[image image/png N bytes]`, never the pixels.
- **LLM layer.** `LLMMessage.images` (`ImagePart`: media type + bytes, user messages only, at most 4). OpenAI-compatible
  providers (OpenAI, OpenRouter, AIRouter, Kimi) send `content` as parts with a `data:` URL (`provider._oa_message`);
  Gemini sends an inline part per image. Text-only messages are unchanged.

Tests: `.venv/bin/python -m pytest tests/vision -q`.
