# Realtime Voice Pipeline

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-004 |
| Title | `WS /voice/stream`: VAD, STT, orchestrator turn, sentence-by-sentence TTS, barge-in, providers |
| Module | [10 LLM, voice and media](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified against fakes and local test doubles; live OpenAI/AIRouter/Vosk/Piper not exercised |
| Owner | Voice |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 3.3 |
| Related Documents | [usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md), [llm_router_and_providers.md](llm_router_and_providers.md), `src/pai/voice/README.md` (wire protocol; linked, not copied), [orchestrator](../01_orchestration/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/voice/` (`session.py`, `service.py`, `runner.py`, `models.py`, `vad.py`, `chunker.py`, `usage.py`, `providers/`), `src/pai/api/routes/voice.py`, `src/pai/config/models/voice.py`, `src/pai/orchestration/orchestrator.py:464-465`, `src/pai/orchestration/streaming.py`, `src/pai/security/guards/stream_guard.py` |

## 2. Problem Statement

A user talks to PAI and hears the answer while the model is still generating it, can interrupt it, and cannot use a spoken
sentence to approve a risky action.

## 3. Current Implementation

### 3.1 Transport and session lifecycle

- `WS /api/v1/voice/stream?token=<login jwt>`; `decode_access_token` (a device-scoped token decodes to `None`, so it is refused with close 4401).
  The first message must be `session.start` within 10 s; the session is bound to a chat session (created or checked by
  `OrchestratorTurnRunner.ensure_chat_session`, `PermissionError` => 4403). Per-user concurrent sessions are limited
  (`limits.max_sessions_per_user`, default 2; 4429). Close codes 4401/4403/4429/4503 are in `api/routes/voice.py:23-34`.
- Frames are typed in `voice/models.py` (client: `session.start|update`, `input.text`, `input.speech`, `response.cancel`, `ping`, `session.end`, binary PCM16LE;
  server: `session.ready`, `state`, `speech.started|stopped`, `transcript.partial|final`, `assistant.status`, `assistant.text.delta|done`,
  `assistant.audio.start|end`, `assistant.interrupted`, `error`, `pong`, `session.ended`). The README of the package is the wire reference.
- `VoiceSession` is transport-agnostic (callbacks `send_event`, `send_audio`); `_Wire` serialises socket writes. Limits: utterance 30 s,
  idle 120 s, session 3600 s, frame 64 KiB (`VoiceLimits`).

### 3.2 One turn

1. `EnergyVAD` (adaptive noise floor, speech-band ratio, minimum voiced time) finds speech; an STT stream (`STTProvider.open`) receives
   PCM while the user talks and yields partials; on end of speech `finish()` returns the final transcript.
2. Echo defence: speech that started while the assistant was talking and never grew into a barge-in is dropped, as is a transcript
   that is 80% or more words the assistant said in the last 25 s (`_is_assistant_echo`).
3. `OrchestratorTurnRunner.run_turn` calls `orchestrator.run(..., reply_sink=sink, context={"mode": "voice"})` with a 120 s timeout.
   The orchestrator sets `Origin.VOICE` for that request (`orchestrator.py:464-465`).
4. Reply text arrives through `ReplySink` (already sanitised, section 4), is split into speakable segments (`SpeechChunker`, markdown,
   URLs and emoji removed by `speakable`) and synthesised `tts_prefetch` (default 2) at a time; playback stays in order.
5. Barge-in (speech of at least `barge_in_min_speech_ms` over the assistant) cancels the LLM stream, TTS and upstream connections and sends
   `assistant.interrupted`; history keeps only the spoken part (`on_interrupted`).

### 3.3 Providers (`voice/providers/factory.py`)

STT: `openai_realtime`, `openai_batch`, `airouter`, `vosk` (free, local), `moonshine` (section 3.5.2), `fake`. TTS: `openai`, `airouter` (whole WAV per sentence), `kokoro` (section 3.5.1), `piper`,
`espeak`, `fake`. `auto` picks OpenAI when a key exists, otherwise the local engines. `VoiceService.build` never raises: failures
leave voice "unavailable" with a reason. `reload()` swaps providers on a settings reload and closes the old ones after 120 s.
Local models download once into `voice.local_models.directory` (only from alphacephei.com and huggingface.co over HTTPS per the package README; the
download code was not read line by line).

### 3.4 Per-user microphone tuning (2026-12-12)

- Two choices in the app's voice screen (tune button, bottom sheet; `frontend/lib/services/voice/voice_tuning.dart`, remembered per device in
  SharedPreferences): **sensitivity** `low|normal|high` and **pause** `quick|normal|relaxed`. Sent as `vad_sensitivity` / `vad_pause` in `session.start`
  (also kept for reconnects) and, when changed mid-call, in `session.update` (applied from the next audio frame).
- `pai/voice/vad_presets.py::tuned_vad` SCALES the admin's `voice.vad` (sensitivity: `energy_threshold` x1.6/1/0.6 and `noise_margin` x1.4/1/0.75, floor 1.05;
  pause: `end_silence_ms` x0.65/1/1.6, floor 200). The base is never replaced, so a user cannot disable detection; `normal` is the admin's value.
  A wake word is NOT implemented (planned: on-device keyword detector that opens the session).
- Tests: `tests/voice/test_vad_presets.py`; `frontend/test/voice/voice_tuning_test.dart` (written but NOT run: no Flutter SDK on this machine).
### 3.5 Self-hosted Whisper and voice health (2026-12-12)

- `voice.speech_to_text.provider: whisper_server` (`voice.speech_to_text.whisper.{api_base, model, api_key, timeout_seconds}`) is `OpenAIBatchSTT` pointed at the `pai-whisper`
  compose service (profile `whisper` in `compose.dev.yaml`: an OpenAI-compatible faster-whisper server, default image
  `ghcr.io/speaches-ai/speaches:latest-cuda`, pinned to GPU `${WHISPER_GPU:-1}`, model cache volume `pai-whisper-cache`, not published on the host).
  The final text is one request per utterance; live captions (`voice.speech_to_text.whisper.partial_interval_seconds`, default 1.5, 0 = off) re-transcribe the audio so far (utterances up to 30 s, about 0.7 s per call on the A6000, never counted as billed audio, a failing caption is skipped), no per-minute cost. The image, its `/health` path and cache directory were written from memory of
  the project and NOT run here: check them on first `docker compose --profile whisper up`.
- Shipped default is now the free local pair: `speech_to_text.provider: vosk` with `vosk-model-en-us-0.22` (large, 1.8 GB, downloaded on first use into `local_models.directory`,
  on the `pai-data` volume) and `tts: piper`. AIRouter settings stay in the file for switching back.
- `GET /admin/voice` (`pai/voice/health.py`, admin only, read-only, no keys): chosen engines, whether voice can start (and why not), live sessions,
  local model files (present, size) and, for `whisper_server`, one 3 s probe of the server's `/health`. Shown as the Voice card on the admin Resources page.
  Tests: `tests/voice/test_health.py`, `tests/admin/test_admin_api.py::test_voice_health_is_admin_only_and_has_no_keys`.

### 3.5.1 Kokoro text-to-speech (2026-12-30)

- `voice.text_to_speech.provider: kokoro` (`voice.text_to_speech.kokoro.{api_base, model, voice, speed, api_key, timeout_seconds}`) is
  `KokoroTTS`, the OpenAI speech client pointed at the same `pai-whisper` (Speaches) service as Whisper: raw 24 kHz PCM, no key, no cost.
  Chosen over running Kokoro inside the backend: the service and its GPU are already there, and the backend image gets no new dependency.
- 54 voices in 9 languages (`kokoro_voice_choices`), in the admin dropdown with *Play sample* and in each user's own voice list.
- The model is installed by the settings reload (`schedule_kokoro_install`), also when Kokoro is only in `auto_order`; not at startup.
  A missing model (HTTP 404) is `not_configured`, so auto mode uses the next engine. `GET /admin/voice` probes the server (`kokoro_server`).
- Measured on the A6000: about 0.12 to 0.29 s to the first audio of a sentence, 0.8 to 2 s for the first request after a model load.
- Limits: a voice speaks one language and is not switched to the language of the reply; the server sends a sentence when it is complete,
  not while it is being generated. Not judged by ear here.
- Tests: `tests/voice/providers/test_kokoro_tts.py`.

### 3.5.2 Moonshine speech-to-text (2026-12-30)

- `voice.speech_to_text.provider: moonshine` (`voice.speech_to_text.moonshine.model`, default `medium-streaming-en`) is `MoonshineSTT`: one loaded
  model, one library stream per utterance, recognition on worker threads, a caption update for every 0.3 s of audio (less often on a slow machine).
- Only the streaming models are offered: they give live captions and are MIT licensed. No Hindi or Kannada.
- **Pinned files.** `config/models/moonshine_catalog.json` lists every model (and the voices for speaking on the device, a later change) with URL, size and
  SHA-256. A file whose hash differs is deleted, never loaded. The library version is pinned to the one the catalogue was made with; a test checks it.
- Measured on 10 synthetic (Kokoro) English sentences, on 4 CPU cores: word errors 6.8 % (tiny), 4.5 % (small), 3.0 % (medium), counting
  "ten" written as "10"; final text 37 to 76 ms after the end of speech; 10 to 30 % of real time. NOT measured with real microphones or accents,
  and not compared with Vosk or Whisper on the same audio.
- Tests: `tests/voice/providers/test_moonshine_stt.py` (a fake library; the last test runs the real one when it is installed).

### 3.5.3 Listening on the device (2026-12-30)

- **The user's choice, per device, default server.** "Where PAI listens" (Settings -> Speech, and the microphone sheet of a call): *Server* streams the
  microphone as before; *This device* turns speech into text there and sends only finished requests. Android and Linux.
- **Models.** `GET /voice/device-models` (signed-in users) returns the catalogue of section 3.5.2. The picker lists the models already on the device
  (used without downloading) apart from those that can be downloaded; picking one downloads it from download.moonshine.ai, checks size and SHA-256 file by
  file, and then uses it. A stopped download goes on with the next missing file. Deleting the model in use returns to the server.
- **Wire.** `session.ready.capabilities.device_listening` says the server knows this; the app then sends `session.update {listening: "device"}` and
  `input.speech {text, speech_ms, finalize_ms}` instead of audio. Old app + new server and new app + old server both keep the server listening. The
  server drops the half-heard utterance on a switch, applies its echo check, answers with `transcript.final`, traces `voice.stt` (`provider: device`) and
  keeps `Origin.VOICE`: recognized speech still approves nothing. Pings count as activity while the device listens (no audio arrives).
- **App.** `frontend/lib/services/voice/device/`: `moonshine_ffi.dart` (the C API), `device_listener.dart` (a worker isolate), `utterance_tracker.dart`
  (end of a request: quiet for the user's pause, 0.4 / 0.6 / 1.2 s, on top of the recognizer's own line ends), `speech_models.dart` (catalogue, files,
  choice). Live captions are local. Cutting in while PAI talks needs two words that are not mostly PAI's own.
- **Fallback.** Model missing, library not loadable, a library error or recognition more than 4 s behind: the server listens again and the call says so.
- **Packaging.** The library comes from Maven Central (AAR) and the GitHub release (Linux), pinned by SHA-256, at build time. The AAR carries its own
  `libonnxruntime.so`, which cannot load the wake word's models, and the wake word's plugin has one of the same name: the build renames Moonshine's to
  `libmoonshineor.so` (`android/app/build.gradle.kts`).
- The server still needs a working speech-to-text engine of its own: a call does not start without one.
- Tests: `tests/voice/test_device_listening.py`; `flutter test test/voice/device_listening_test.dart test/ui/speech_place_picker_test.dart` (two of them run
  the real library when `PAI_MOONSHINE_LIB`, `PAI_MOONSHINE_MODEL`, `PAI_MOONSHINE_WAV` are set).

### 3.5.4 Speaking on the device, and the server's voice in the app (2026-12-30)

- **The user's choice, per device, default server.** "Where PAI speaks" sits under "Where PAI listens" (section 3.5.3) and works the same way: voices
  already on the device are used without downloading, others are downloaded and checked. The two choices are independent. Voices share most of their
  files, so the size shown is what is still missing (a second Kokoro voice is about 0.5 MB). About fifty voices are offered language by language, the
  Piper ones first: on four desktop cores Piper needs 0.06 to 0.08 s of work per second of speech, Kokoro 0.36 to 0.42 s.
- **Wire.** `session.ready.capabilities.device_speaking`; the app sends `session.update {speaking: "device"}`. The server then runs no text-to-speech:
  it sends each piece as `assistant.speak {response_id, segment, text}`, then `assistant.speak.end`. The app answers with `output.progress
  {response_id, begun, done}` as pieces start to be HEARD. Only those count as spoken: for the history of an interrupted reply, the echo check, the
  `speaking` state and `voice.latency`. Claims are capped at what was sent, and a device that goes silent holds a turn at most 20 s plus the
  time a slow voice needs for the text. Trace: `voice.tts`, `provider: device`.
- **App.** `device_speaker.dart` (a worker isolate; the voice is loaded once per call), `device_reply.dart` (order, what was heard, cutting in, giving up).
- **Fallback.** Voice missing, a library error, or two sentences in a row that took longer to make than to say: what was made is played, then
  `session.update {speaking: "server"}` makes the server speak the pieces that were not begun.
- **The server's voice** could be chosen only on the web Settings page. The same choice (`/voice/voices`, saved on the account) is now in the app under
  *Server*, with *Listen* for a sample (not during a call: the speaker belongs to it). Changed in a call, it applies from the next answer.
- **Limits.** A voice speaks one language; a reply in another one is mispronounced. Changing the choice in the middle of a sentence cuts that sentence off.
  Speed and sound on a real phone are not verified.
- Tests: `tests/voice/test_device_speaking.py`; `flutter test test/voice/device_speaking_test.dart test/ui/speech_place_picker_test.dart` (the real library
  speaks when `PAI_MOONSHINE_LIB` and `PAI_MOONSHINE_VOICES` are set).

### 3.6 Wake words (2026-12-12)

- **Engine: openWakeWord, on the device.** The server only provides the list and the custom models (`pai/voice/wake_words.py`, `voice.wake_word.*`).
  `GET /voice/wake-words` (pretrained words from openWakeWord: alexa, hey_mycroft, hey_jarvis, hey_rhasspy, timer, weather, plus custom models found in
  `custom_dir`), `GET /voice/wake-words/{id}/model?format=onnx|tflite` (custom only; id and format matched against fixed patterns, no caller path, symlinks refused),
  `POST /voice/wake-words/requests` ("ask for my own phrase": 3 to 40 letters/digits/spaces/apostrophes, at most `max_open_requests_per_user` open).
- **Custom words** are trained by a person (openWakeWord's training notebook), not by PAI. The admin drops `<id>.onnx`/`.tflite` in `custom_dir` and marks the request
  done (`GET /admin/voice/wake-requests`, `POST /admin/voice/wake-requests/{id}/resolve`); the word then shows in every user's list. Requests are a small JSON file, not a table.
- **App:** Profile -> Preferences -> "Wake word": on/off switch, dropdown of the words, "Ask for my own wake word". The choice is saved per device.
- **Detector (Flutter, on the device):** `frontend/lib/services/voice/wake/`. `WakePipeline` is the openWakeWord streaming pipeline behind a `WakeInference`
  interface: 80 ms chunks (1280 samples) of 16 kHz PCM16, a 1760-sample mel window (480 samples of context), mel = output / 10 + 2, an embedding of the last 76 mel
  frames per chunk, the word model over the last 16 embeddings. `WakeTrigger` (threshold 0.5, 2 chunks in a row, 5 warm-up chunks, 2 s cooldown) turns scores into
  detections. `OnnxWakeInference` runs the three models with the `onnxruntime` package; `WakeModelStore` downloads the pretrained models once from the openWakeWord v0.5.1
  release and checks pinned SHA-256 values (a mismatch is refused), and fetches custom models from this server. `OpenWakeWordDetector` owns the microphone;
  `WakeWordController` (started in `app.dart`) listens only while the app is in front and a word is switched on, stops the detector to free the microphone, opens the
  voice screen (same as the Talk button) and listens again when the call ends. Audio is scored on the device and dropped.
- **Verified here:** `scripts/wake_word_reference.py` runs the same pipeline in Python on the real models: model input/output names and shapes match, 8 mel frames per chunk,
  and a Piper-synthesized "hey jarvis" scores 0.998 while unrelated speech stays at 0.000.
- **Background listening and the panel (Android):** `WakeWordService` (Kotlin, `android/.../wake/`, foreground service of type `microphone`, permissions
  `FOREGROUND_SERVICE` + `FOREGROUND_SERVICE_MICROPHONE`) keeps the process allowed to use the microphone in the background so the detector (in the Flutter engine) keeps
  hearing the word. It records nothing; it shows a notification ("Listening for ...", "Turn off" button, which also switches the setting off). Android only lets such a
  service START while the app is visible, so `WakeWordController` starts it when wake words are on and the app is in front; if Android refuses, the background does not listen.
  **On the wake word with the app in the background, no screen opens**: `BackgroundVoiceSession` runs the normal voice session (same server and chat history) and the floating
  accessibility panel (`PaiOverlay`) opens by itself showing Listening / Thinking / Speaking, what was heard and an **End voice** button (`pai/overlay` `setVoice`, action `voice_end`);
  the notification text follows the same phases. It ends on End, after 10 s of silence at the start, 15 s idle afterwards, or 5 min. With the app in front the voice screen opens as before.
- **Limits:** the panel needs the user's Accessibility switch for PAI (without it only the notification shows state); if the app is removed from recents the engine and the
  detector stop (the service alone cannot hear the word); some phone makers kill background services unless battery optimisation is turned off for PAI; on Android 13+ the user must
  allow notifications or the service runs without a visible notification.
- **NOT run:** all Dart and Kotlin (no Flutter SDK or Android build here), in particular the `onnxruntime` package calls (`OnnxWakeInference`, written from memory), the
  foreground-service start rules on a real phone, and `pubspec.lock` (run `flutter pub get`).
- Tests: `tests/voice/test_wake_words.py`; `frontend/test/voice/wake_word_test.dart`, `frontend/test/voice/wake/wake_pipeline_test.dart`, `wake_word_controller_test.dart` (written, NOT run: no Flutter SDK here).

## 4. Security Claims Checked

| Claim | Result | Evidence |
|---|---|---|
| Replies stream through `StreamingSanitizer`, never raw | Confirmed for the paths that feed users: both the streamed reply and text delivered directly are pushed to the sink only after the sanitizer (`orchestrator.py:963-969`, `1210`, `1226`). The only other caller of `stream_request` outside the router is the admin LLM test endpoint, which streams raw model text to an admin (`api/routes/admin.py:523`) | grep of `stream_request` / `on_delta(` |
| Voice requests carry `Origin.VOICE` | Confirmed | `orchestrator.py:464-465`; enum comment `common/enums/permission.py:26-28` |
| Sensitive actions started by voice need on-screen approval | Confirmed in principle: `OriginPolicy` returns `APPROVAL_REQUIRED` for any non-`USER_DIRECT` origin with write/create/update/delete/execute/control/share/manage actions (`security/policies/builtin/origin_policy.py:21`); approval happens only through `POST /tasks/{id}/confirm` (authenticated REST), and no voice frame type maps to a confirmation (`voice/models.py` client messages). Read actions by voice need no extra approval | code reading |
| "Spoken confirmations are never accepted; the voice prompt tells the model to point the user to their screen" | Confirmed: `prompts/chat/reply/v1.7.0.j2:51-52` (current version; the voice README names v1.2.0, which is stale) | prompt file, `_meta.yaml` `current: v1.7.0` |
| Transcripts pass through PromptGuard, memory guard and authorization like typed text | Confirmed by construction (they enter `orchestrator.run` as the goal); not separately traced | `voice/runner.py:57-63` |
| No test pins `Origin.VOICE` to approval-required | Gap: only `tests/consent/test_scopes.py` mentions the origin; `tests/voice` has no such test | grep |

## 5. Implementation Status and Limitations

Implemented. Verified with fakes: `tests/voice` (97 test functions in test_session, test_tts_prefetch, test_usage, test_voice_route,
test_local_voice_e2e, providers/) passed in the 265-test run (`.venv/bin/python -m pytest tests/llm tests/voice tests/vision tests/generation -q -p no:cacheprovider`).
The package README states the OpenAI event shapes were written from documentation and tested only against local fakes; this audit
did not change that: **no live provider session was run**.

- Speech cost is not attributed to the user or limited ([usage_limits_and_cost_tracking.md](usage_limits_and_cost_tracking.md)).
- The login JWT travels in the query string (as the device socket does), so it can appear in proxy or access logs; terminals use a single-use ticket instead. Marked as a design inconsistency, not a defect.
- AIRouter TTS cannot stream: first audio waits for a whole WAV per sentence (documented in CLAUDE.md).
- `voice/README.md` is stale on the prompt version (v1.2.0 vs current v1.7.0).
- **Live captions of both sides (2026-12-17, ISS-0387).** The server always sent `transcript.partial|final` and `assistant.text.delta|done`, but the app's voice screen showed none of them by design (only the state label and, in the quiet look, the last final line), and the app's `VoiceController` did not even rebuild on partials or tokens; the web page put partials in a small status line above the composer and the user's words reached the thread only at the final. Both now show call-style captions: `VoiceCaptions` (`frontend/lib/services/voice/voice_captions.dart`) and its web twin `voice-captions.js` (served publicly at `/voice-captions.js`) keep one line per user turn / assistant response, a partial replaces itself in place, the reply grows token by token, `assistant.interrupted` keeps only `spoken_text` (marked cut), late tokens of a closed reply are dropped, partials heard while the state is `speaking` (PAI's own voice) are hidden until they become a real barge-in, and speech that never became a request is removed at `idle`. The app draws them in `VoiceCaptionsView` (You right, PAI left, newest at the bottom, the orb shrinks to make room; both looks); the web draws them as live chat messages labelled You / PAI. The reply text can appear slightly ahead of the audio (it is the streamed text, not synced to playback). The app still needs a live provider run on a phone; the web and app were checked with scripted frames.
- **On-device wake word: warm-up (2026-12-14, ISS-0290).** `WakeTrigger` ignored only the first 5 chunks (0.4 s), but the mel buffer needs about 10 chunks and the embedding buffer 16 more, and both start as zeros, so the score model read zero padding right after the detector started (the user saw voice open on its own as soon as the wake word was switched on). The default warm-up is now `WakePipeline.fillChunks` (27 chunks, about 2.2 s). Reported on a real phone; the false trigger was NOT reproduced here (the models are downloaded by the app) and the fix is not yet confirmed on a device. Other suspects if it persists: the detector's microphone runs with Android's automatic gain and noise suppression on, which the openWakeWord models were not trained on; the release build's R8 renamed the ONNX runtime classes (keep rule in PR #351).

## 6. Tests

Captions (ISS-0387): `frontend/test/voice/voice_captions_test.dart`, `voice_controller_test.dart`, `voice_screen_test.dart`, `voice_long_reply_test.dart` (both looks, four sizes), goldens `quiet_voice_*` and `voice_*`; `tests/admin/js/voice_captions.test.mjs`; `tests/voice/test_web_voice_captions.py`.

`tests/voice/test_session.py`, `test_tts_prefetch.py`, `test_usage.py`, `test_voice_route.py` (real Starlette websocket, fake STT/TTS, close codes, session limit),
`test_local_voice_e2e.py`, `tests/voice/providers/`. All passed (265 total across the four folders).

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
| 2026-12-12 | 1.1 | Added `whisper_server` STT, `pai-whisper` service, `GET /admin/voice`, local-engine defaults | Voice failed with no AIRouter key; better local STT on a free GPU |
| 2026-12-12 | 1.2 | Per-user VAD sensitivity and pause (`vad_sensitivity`, `vad_pause`) | Users in noisy rooms or with slow speech need their own setting |
| 2026-12-12 | 1.3 | Wake-word catalog, custom-word requests, settings UI, on-device openWakeWord detector | Hands-free start of a voice session |
| 2026-12-12 | 1.4 | Missing local models (Vosk, Piper) download on a background thread; `VoiceModelPending`; the service starts unavailable and rebuilds itself when the download ends; stale `.part` files removed | Server start-up blocked on a 1.8 GB download (ISS-0220) |
| 2026-12-12 | 1.5 | Mic button in the user web chat (`api/user/chat.html`): hands-free session over `WS /voice/stream` (capture by AudioWorklet, downsampled to `input_sample_rate`, queued PCM playback dropped on `assistant.interrupted`, captions and replies shown as chat bubbles in the same chat session). Hidden when the browser has no `getUserMedia`/`AudioWorklet`; needs https or localhost. Verified by syntax check and page served only, not with a real microphone | Web chat had no voice entry point |
| 2026-12-12 | 1.6 | `pai-https` Caddy service in `compose.yaml` / `compose.dev.yaml` (`docker/Caddyfile`, `tls internal`, `default_sni` so IP URLs work, port 8443, `docs/https.md`) | Web chat voice needs a secure context; the site was opened over `http://<lan-ip>:8000` |
| 2026-12-12 | 1.7 | A failed batch STT call (HTTP error, timeout) raises `VoiceProviderError`; the session emits `stt_failed` to the client; `voice.whisper.timeout_seconds` 30 -> 120; the Whisper model must be installed once (ISS-0223); `espeak` added to the backend image | Web chat showed "Listening…" forever when the speech server failed |
| 2026-12-12 | 1.8 | Live captions for `whisper_server`: `OpenAIBatchSTT(partial_interval=...)` re-transcribes the buffer while the user talks and the web chat shows it in the status line; `voice.whisper.partial_interval_seconds` | Whisper gave no partial text, so the user saw only "Listening…" |
| 2026-12-12 | 1.9 | `voice.piper_voice` is a labelled dropdown in admin Settings (`config/models/voice_catalog.py`: 21 checked Piper voices, male and female, US and British; schema key `x-choices`, editor kind `choice` with a "Custom name…" entry; any other name still validates and an unlisted current value shows as "(current)") | Changing the voice meant knowing Piper's file names |
| 2026-12-12 | 2.0 | **Voice config restructured** (breaking, no migration: the old flat keys are rejected as unknown): `voice.speech_to_text` and `voice.text_to_speech` each hold `provider` plus one block per engine (`openai`, `airouter`, `whisper`, `vosk` / `openai`, `airouter`, `piper`, `espeak`, each with its own `api_base`/`api_key`/`model`/`voice`), `voice.local_models` {directory, auto_download} for Vosk and Piper; new `espeak.voice`; admin Settings shows only the block of the selected provider (schema `x-visible-when`, `x-label`) and redraws when the provider changes. Saved overrides must use the new keys (a flat `voice.stt` in `overrides.yaml` stops startup) | Voice settings were one long flat list; users could not tell which belonged to the chosen engine |
| 2026-12-12 | 2.1 | **Per-user voice settings on the web Settings page** (new "Voice" section). (a) Assistant voice: `GET/PUT /voice/voices`, `POST /voice/voices/sample` (`pai/voice/user_voice.py`); the choice is stored in `users.voice_prefs` (JSON, new column added by `upgrade_schema`) and used by `/voice/stream` unless `session.start.voice` is given. `PiperTTS` now holds several voices (`piper.max_loaded_voices`, LRU; only catalog names are ever loaded or downloaded; a voice still downloading falls back to the default and the sample route answers 202). Admin switch `text_to_speech.user_can_choose_voice`; samples only for the local engines (paid engines would cost money per click), 1.5 s per-user rate limit. (b) Microphone sensitivity and pause length are kept in the browser (`voice-prefs.js`, `localStorage`) and sent in `session.start` as `vad_sensitivity` / `vad_pause`. (c) Wake words: the page lists `GET /voice/wake-words` and sends custom-phrase requests; detection still runs in the PAI app, not the browser. Tests: `tests/voice/test_user_voice.py`, `tests/admin/js/voice_prefs.test.mjs` | Users could not choose how PAI sounds or tune the microphone from the web |
| 2026-12-12 | 2.2 | **Admin Settings dropdowns:** `voice.language` (29 ISO codes, "not set" = detect) and `voice.speech_to_text.whisper.model` (12 faster-whisper models) are dropdowns with the usual "Custom name…" entry; the Piper voice field has a **Play sample** button (`POST /admin/test/voice-sample`: any catalog voice, downloaded on first use, 202 while it is getting ready, 409 unless Piper is the running engine; `PiperTTS.permit`). Added the community voice `en_GB-jarvis-medium` (`COMMUNITY_PIPER`, fetched from its own repository for that exact name only) | Admin had to type language codes and model ids by hand and could not hear a voice before saving it |
| 2026-12-12 | 2.3 | **Admin "Wake words" page** (Manage): lists users' wake-word requests (`GET /admin/voice/wake-requests`, open by default, user shown by e-mail), **Done** (asks for the model id, the file name in `voice.wake_word.custom_dir`, plus an optional note) or **Reject** (with a reason) through `POST /admin/voice/wake-requests/{id}/resolve`; the user sees the status and note in Settings → Voice. Training the model stays manual (openWakeWord). Test: `tests/voice/test_wake_words.py::test_admin_lists_and_resolves_requests_and_the_user_sees_the_outcome` | Requests were only reachable through the API |
| 2026-12-14 | 2.4 | **Wake-word warm-up:** no detection until the mel and embedding buffers hold real audio (`WakePipeline.fillChunks`). Tests: `frontend/test/voice/wake/wake_pipeline_test.dart` | The detector fired right after being switched on |
| 2026-12-17 | 2.5 | **Live captions in voice mode** (app and web, both looks): both speakers' words while they are said (`VoiceCaptions`, `voice-captions.js`, `VoiceCaptionsView`); echo partials hidden while PAI speaks, a cut reply keeps only what was spoken (ISS-0387) | The user saw no transcript of either side during a call |
| 2026-12-17 | 2.6 | The app's voice call outlives its screen: floating bubble, Android microphone service, notification and bubble over other apps ([PAI-FE-012](../13_frontend/voice_call_bubble.md)); the web call still ends when the chat page is left | Leaving the voice screen ended the call |
| 2026-12-22 | 2.7 | Test fix: the custom-TTS-engine test built its config with the removed `tts=` field; it now sets `text_to_speech.provider` | ISS-0395 |
| 2026-12-23 | 2.8 | Test fix: the test for a second voice session waits until the first one's slot is free instead of a fixed 0.2 seconds | ISS-0428 |
| 2026-12-23 | 2.9 | A user's voice slot is freed also when the connection ends while its session is closing | ISS-0430 |
| 2026-12-30 | 3.0 | **Kokoro** text-to-speech on the self-hosted speech server (section 3.5.1) | A more natural free voice than Piper |
| 2026-12-30 | 3.1 | **Moonshine** speech-to-text on the server (section 3.5.2) | A free engine with live captions that a CPU keeps up with |
| 2026-12-30 | 3.2 | **Listening on the device** (section 3.5.3) | Lower latency, live words, the audio stays on the device |
| 2026-12-30 | 3.2.1 | **The first sentence has the user's voice** (ISS-0504): `VoiceSession.start` prepares it and `PiperTTS.synthesize` waits for a voice that is on disk; the default speaks only during a download | Calls began in the default voice and changed after a sentence |
| 2026-12-30 | 3.3 | **Speaking on the device; the server's voice chosen in the app** (section 3.5.4) | Lower latency, no audio over the network; the voice could only be picked on the web |

## 8. Deep audit 2026-12-11

Full results: [llm_robustness_audit.md](llm_robustness_audit.md) section 4. With the session harness and the real `OrchestratorTurnRunner`: ISS-0084 CONFIRMED (a `UsageLimitExceeded` is spoken as "Sorry, something went wrong with that request."); a spoken "yes I confirm, approve it" reaches `orchestrator.run` as a new goal with `context={"mode": "voice"}` and no task id, so no spoken phrase can approve a task; barge-in, oversize-frame, idle-timeout and no-leak tests pass. Note: a remembered "always" grant still applies to `Origin.VOICE` requests (`tests/consent/test_scopes.py:252` asserts only that policy decides). STT/TTS cost is unattributed (ISS-0080 CONFIRMED by reading). Live providers still not run.


## Whisper model auto-install (change history)

- Cause: Speaches does not download a model on a transcription request (HTTP 404 "not installed locally"), so choosing a new model in the admin panel broke STT until it was installed by hand.
- Change: `pai/voice/whisper_install.py` (`ensure_whisper_model`, `schedule_whisper_install`); `_reload_voice` in `pai/config/reload.py` starts a background check/install (`GET /v1/models`, then `POST /v1/models/{id}`) whenever voice settings are reloaded with `speech_to_text.provider: whisper_server`. Not done at startup; the first reload or a manual install covers that.
- Test: `tests/voice/test_whisper_install.py`.

## Change 2026-12-22 (low-severity batch)

ISS-0084: `OrchestratorTurnRunner` answers `UsageLimitExceeded` with the limit message (status failed). Test: `tests/voice/test_voice_route.py`.


## Change 2026-12-23 (live captions, echo, spoken tool steps)

- **Captions arrived all at once.** `VoiceSession.on_audio` awaited `STTStream.push` for every frame, so an engine slower than real time (the 1.8 GB Vosk model on a CPU) held the receive loop and the audio piled up; partials came late and in a burst. Now each utterance has a `feed` queue and a `_feed_stt` task (`_Utterance.feed`, `feed_task`): `on_audio` only enqueues, the recognizer reads at its own pace, `_finalize` drains the queue before `finish()` so nothing the user said is lost, and a warning is logged when more than 50 frames (about 2 s) wait. Test: `tests/voice/test_session.py::test_a_slow_recognizer_does_not_hold_back_the_microphone_loop`. A smaller Vosk model is still the real fix for a slow host.
- **Assistant heard as the user.** The app asked `record` for `echoCancel` but kept Android's default audio source, where the platform echo canceller does not apply. `MicCapture` now uses `AndroidAudioSource.voiceCommunication`. The server's text-overlap echo filter (`_is_assistant_echo`) is unchanged. Not verified on a device.
- **Spoken tool steps** (PAI-VOI-spoken-status, a small feature of this pipeline): `OrchestratorTurnRunner` also forwards `dag.task_started` titles as `assistant.status` frames with stage `step` (`STEP_STAGE`); the voice screen shows them as the state label. With `spoken_status` on, the session speaks the title once through the normal speaker, only before the reply text starts. `voice.spoken_status` (default false) is the admin default; a client overrides it with `spoken_status` in `session.start` / `session.update` (`VoiceTuning.spoken_status`, the "Say what PAI is doing" switch in the microphone sheet, kept on the device). No new frame type. Tests: `test_tool_steps_are_spoken_only_when_the_user_asked_for_it`, `frontend/test/voice/voice_tuning_test.dart`.
