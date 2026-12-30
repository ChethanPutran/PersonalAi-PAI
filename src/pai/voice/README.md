# Realtime voice

A ChatGPT-voice-style conversation with the assistant, **streaming end to end**:

```
mic PCM ─► EnergyVAD ─► STT stream ─► transcript ─► orchestrator (plan · tools · memory)
                         │ partials                        │ reply tokens (streamed)
                         ▼                                 ▼
                    live captions                 StreamingSanitizer ─► SpeechChunker (sentences)
                                                                          │
speaker ◄─ PCM ◄──────────────── TTS stream ◄─────────────────────────────┘
```

* The user's speech is fed to STT **while they talk** (partial transcripts).
* The reply is spoken **sentence by sentence while the LLM is still generating** — the first
  audio starts after the first clause, not after the whole answer.
* **Barge-in**: speech over the assistant cancels the LLM stream, the TTS and the upstream
  connections immediately; the client is told to flush its queued audio. History keeps only
  the part the user actually heard.

## Wire protocol — `WS /api/v1/voice/stream` (`Authorization: Bearer` header or a single-use `?ticket=` from `POST /auth/stream-ticket`; the deprecated `?token=<jwt>` only while `allow_token_in_url` is on: ISS-0442)
Typed in `models.py` (the single source of truth).

| direction | frame | content |
|---|---|---|
| → server | binary | raw PCM16LE mono at `input_sample_rate` (20–100 ms per frame) |
| → server | text | `session.start` (first!), `input.text`, `input.speech`, `output.progress`, `response.cancel`, `session.update`, `ping`, `session.end` |

`session.start` / `session.update` may carry `vad_sensitivity` (`low|normal|high`) and `vad_pause` (`quick|normal|relaxed`): the user's own tuning, applied to that session's VAD by scaling the admin's `voice.vad` values (`pai/voice/vad_presets.py`); `normal` or absent = the admin's values. An unknown word is refused (`extra=forbid`, enum).
`session.update` may carry `listening` (`server|device`, only when `session.ready` says `capabilities.device_listening`): with `device` the client sends no audio but `input.speech {text, speech_ms, finalize_ms}`, one finished request recognized on the device, handled like our own transcript.

`speaking` (`server|device`, only with `capabilities.device_speaking`) works the same for the reply: with `device` there are no audio frames but `assistant.speak {response_id, segment, text}` pieces and `assistant.speak.end`; the client reports `output.progress {response_id, begun, done}`, and only pieces that began to play count as spoken.
| ← client | binary | raw PCM16LE mono at `output_sample_rate`, between `assistant.audio.start` / `.end` |
| ← client | text | `session.ready`, `state`, `speech.started/stopped`, `transcript.partial/final`, `assistant.status`, `approval.requested`, `approval.resolved`, `assistant.text.delta/done`, `assistant.audio.start/end`, `assistant.interrupted`, `error`, `pong`, `session.ended` |

On `assistant.interrupted` the client **must drop audio it has queued but not yet played**.
Clients should enable platform echo cancellation (the server also ignores speech that never
grows into a real barge-in while the assistant is talking, to stop it hearing itself).

Close codes: 4401 unauthenticated · 4403 session belongs to someone else · 4429 too many
sessions · 4503 voice unavailable. `GET /api/v1/voice/capabilities` reports availability.

## Text chat streams too
`POST /api/v1/chat/stream` (SSE: `status`, `delta`, `done`, `error`; honours `Idempotency-Key`;
closing the connection stops the request) and `chat.delta` / `chat.reply_done` events on the
chat status WebSocket. Voice and text share one mechanism: the orchestrator pushes sanitized
text into a `ReplySink` (`orchestration/streaming.py`).

## Security model
* **Nothing the model streams reaches the screen or the speaker unsanitized.**
  `security/guards/stream_guard.py` redacts secrets and strips tool-call envelopes
  *incrementally* (words are released whole; suspicious lines are held until judged).
* **Voice requests have their own origin (`Origin.VOICE`).** Speech can be spoofed (another
  person, a TV, a recording), so sensitive actions started by voice need **on-screen
  approval** like autonomous ones. **Spoken confirmations are never accepted** — the voice
  prompt (chat.reply v1.2.0) tells the model to point the user to their screen.
* Transcripts are user text: they go through the same PromptGuard, memory guard and
  authorization pipeline as typed text.
* Limits: per-user concurrent sessions, utterance length, idle and total duration, frame size.

## Providers — chosen by config (`voice.speech_to_text.provider`, `voice.text_to_speech.provider`)
Each side has its own block per engine (`voice.speech_to_text.vosk`, `voice.text_to_speech.piper`, ...); only the block of the selected provider is used, and the admin Settings page shows only that one.
| | OpenAI (needs a key) | **Free / local (no key)** |
|---|---|---|
| STT | `openai_realtime` (streaming, partials) · `openai_batch` | **`vosk`** — streaming with partials, CPU, ~40 MB model · **`moonshine`** — streaming with partials, CPU, 45 to 270 MB models |
| TTS | `openai` (streaming PCM) | **`kokoro`** — most natural, on the self-hosted speech server (`pai-whisper`) · **`piper`** — natural neural voice, CPU · `espeak` — tiny, robotic |

`auto` (the default) uses OpenAI when `OPENAI_API_KEY` / `voice.api_key` is set, otherwise the
free engines — so voice works out of the box. Install them with
`pip install 'ai-personal-agent[voice-local]'`; models download once into `voice.models_dir`
(only from alphacephei.com / huggingface.co over HTTPS, written atomically, zip-slip checked).
Other languages/voices: set `voice.speech_to_text.vosk.model` / `voice.text_to_speech.piper.voice`.

**Moonshine** (`voice.speech_to_text.provider: moonshine`): one model per language and size, chosen with
`voice.speech_to_text.moonshine.model`. English has `medium`, `small` and `tiny`; Spanish, German, Japanese, Arabic, Vietnamese,
Chinese and Tagalog have smaller ones; there is none for Hindi or Kannada. What may be downloaded, from where and with which
SHA-256 is `config/models/moonshine_catalog.json` (written by `scripts/generate_moonshine_catalog.py`; regenerate it when the
pinned `moonshine-voice` version changes).

**Kokoro** (`voice.text_to_speech.provider: kokoro`) needs the `pai-whisper` service (compose profile `whisper`, Speaches) or any
other server with the same `/v1/audio/speech` API. The server does not download the model on a request: saving the setting in the
admin panel installs it in the background (`whisper_install.py`); when the provider is set in `config.yaml` instead, install it once
with `POST <api_base>/models/speaches-ai/Kokoro-82M-v1.0-ONNX`. A voice speaks one language, so pick one for the reply language.

Any other engine plugs in with one call and is then selected by name in the config:
```python
from pai.voice.providers.factory import register_stt, register_tts

register_tts("my_engine", lambda cfg: MyTTS(...))  # voice.text_to_speech.provider: my_engine
```
`VoiceService.build` never raises: if nothing usable is configured the server still starts and
voice reports `voice_unavailable` with the reason.

## Not verified against live services
The OpenAI request/event shapes were written from the documented API and tested against
local fakes only. Run a real session once with a key before relying on them.

## Wake words

Detection runs ON THE USER'S DEVICE (openWakeWord models); the server never listens for it. `GET /voice/wake-words` lists the pretrained
openWakeWord words plus any custom model an admin put in `voice.wake_word.custom_dir` (`<id>.onnx` / `<id>.tflite`), `GET /voice/wake-words/{id}/model`
serves a custom model to a signed-in device, and `POST /voice/wake-words/requests` lets a user ask for a phrase of their own. An admin trains the model with
openWakeWord, drops the files in `custom_dir`, and marks the request done (`GET /admin/voice/wake-requests`, `POST .../{id}/resolve`). See `wake_words.py`.

## Approval prompts

A risky step in a voice conversation waits for the user. The session subscribes to `task.confirmation_requested` / `task.confirmation_resolved` (same user, same conversation, asked for by this device) and sends `approval.requested` {task_id, capability, reason, confirmation} and `approval.resolved` {task_id, outcome}. The web page opens its approval dialog; the answer is a click (`POST /tasks/{id}/confirm`). Nothing in this package can approve: a spoken "yes" is an ordinary message (`Origin.VOICE`), and `tests/voice/test_approval_prompt.py` fails if the package gains a confirm call. The frame carries only the server's masked summary, never raw parameters. The app asks the same way: a dialog in the app, a pop-up over other apps (PAI-FE-012).

With `spoken_status` on, an approval nobody answers is mentioned aloud after `voice.approval_reminder_seconds` (10; 0 = never), then after twice as long, three times at most. It is a fixed sentence that points to the screen.
