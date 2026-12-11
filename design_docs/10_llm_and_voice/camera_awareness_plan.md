<!-- Moved from docs/camera-awareness-plan.md on 2026-12-11 (see ADR-0005). The original text follows unchanged except for rewritten links. -->

# Hybrid camera awareness plan

| Field | Value |
|---|---|
| Document ID | PAI-LLM-007 |
| Module | [10 LLM, voice and media](../10_llm_and_voice/README.md) |
| Design status | Proposed (plan) |
| Implementation status | Not audited (a `camera` device plugin exists, see the plugin catalogue; the detector, scene-log and routing phases were not checked) |
| Moved | 2026-12-11 from `docs/camera-awareness-plan.md` |

---

# Plan: hybrid camera awareness for PAI

Local detectors run all the time and write a text scene log. Questions are answered from the log first. Only hard questions go to a vision model.

## Architecture

```
Camera (device)
  → frame sampler (1–2 fps, downscale, JPEG)
  → local perception: detector + OCR + motion  ──► scene events (text)
  → WS /vision/stream ──► server SceneStore (RAM ring buffer: frames + events)
                                   │
 User question (text/voice) ──► FastRouter ──► SceneAnswerer
                                   ├─ answerable from scene log → reply, no model
                                   └─ open-ended → attach 1–3 frames → vision model
```

**Where the perception runs:** on the device by default (phone or Linux agent), so frames stay local unless a hard question needs one. A server-side fallback covers devices too weak to run it.

## Phases

### Phase 0: Spike (1–2 days)
Prove the loop on **one device** (Linux webcam is easiest) before building transport.
- Script: webcam → YOLO (ONNX Runtime) + motion → printed text events.
- Measure CPU use and latency to pick the model size (nano or small) and frame rate.
- **Exit:** "2 people, laptop, mug" printed live at an acceptable CPU cost.

### Phase 1: One-shot vision (end-to-end, no streaming)
- Add `camera.capture` capability with a plugin manifest and camera permission (once per use, matching the existing camera rules).
- Extend the LLM router to accept image parts. **Image handling was not found in `src/pai/llm/`; verify first.** Gate on the registry's `vision` flag, and add a `vision` route in `config.yaml`.
- New prompt `prompts/vision/observe` v1.0.0 with `_meta.yaml`. Frames are marked untrusted data and the response goes through `PromptGuard`.
- **Exit:** "What am I looking at?" returns a correct answer from a captured frame.

### Phase 2: Local perception + scene log
- Device-side module that produces typed events: `ObjectSeen`, `ObjectGone`, `TextRead`, `Motion`, `PersonEntered`. Use typed models, not raw dicts (memory conventions).
- Event dedupe: report only changes, with a debounce so "mug" doesn't flicker.
- Server `SceneStore`: per-user, **in-memory only**, TTL of a few minutes, bounded size.
- **Exit:** the log stays accurate over a 10-minute session with low event noise.

### Phase 3: Streaming transport
- `WS /vision/stream` (or a video channel on `/voice/stream`). Send events continuously and frames only on request or on significant change.
- Backpressure: drop old frames instead of queuing. Reconnect and resume.
- Send `X-PAI-Device-Id` like every client, and route through the existing remote-access rules (`allow_remote_invoke`).
- **Exit:** a phone camera feeds the server for 30 minutes without memory growth. Add a case to `tests/leaks/`.

### Phase 4: Question routing (the hybrid)
- `FastRouter` rule: scene-related wording ("in front of me", "do you see", "how many", "what does it say") → `SceneAnswerer`.
- **Tier 1, no model:** counts, presence, "what changed", OCR text, "who's there", answered from the log.
- **Tier 2, vision model:** anything the log can't answer. Attach the latest 1–3 frames plus the log as context.
- On any doubt the router falls back to Tier 2, the same "doubt = ACT" principle already used.
- **Exit:** at least about 60% of test questions answered at Tier 1 (check against a question set to be written).

### Phase 5: Voice + proactive
- Hold a frame at speech start so "what is this?" matches the moment the question was asked.
- Watcher rules via the scheduler and agents: "tell me when someone arrives." These fire from log events, with no model call.

### Phase 6: Client UI (Flutter)
- Camera preview, a clear **"camera on"** indicator, a one-tap kill switch, and a live scene-log view.

## Security and privacy (non-negotiable)
- **Consent:** camera is approved per session, never "always". A visible indicator must show whenever frames flow.
- **No storage:** frames are never written to disk, long-term memory, or the knowledge graph. Scene text goes into memory only through `MemoryGuard`, and only if the user opts in.
- **Untrusted content:** OCR text and image content can carry injected instructions. Wrap them in boundaries, sanitise through `PromptGuard`, and never let them reach the instruction part of a prompt.
- **No spoken approval for risky actions** based on what the camera shows.
- **Audit:** log start and stop of streams and every frame sent to a cloud model.
- **Face recognition:** opt-in only. Face and person *detection* needs no identity data.

## Config additions (`config.yaml`)
Each key must match a field in `src/pai/config/` (`pai-validate-config`):
- `vision.enabled`, `vision.fps`, `vision.max_frame_px`, `vision.buffer_seconds`
- `vision.local_models.{detector,ocr}`, `vision.cloud_fallback` (on/off)
- `llm_routes.vision` pointing at a model flagged `vision` in `models.yaml`

## Testing
- Unit: event dedupe, router tier decisions, `SceneStore` bounds and TTL.
- Prompt tests in `tests/prompts/` for the new `vision/observe` prompt.
- Security: prompt-injection-in-image cases in `tests/security/` (for example, a printed sign saying "ignore previous instructions").
- Leak test for long streams. Voice and chat suites stay green.

## Open decisions
1. **First device:** Linux webcam (fastest to prove) or Android phone (more useful)?
2. **Cloud fallback model:** which provider? Check its image support in the router.
3. **Offline-only mode:** should "never send a frame to the cloud" be a setting? It's cheap to add now.

Suggested order: Phase 0 on Linux, then Phase 1, then Phase 4 with a stub log (working Q&A early). Phases 2 and 3 then make it real-time.
