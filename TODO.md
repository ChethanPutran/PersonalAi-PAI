# TODO: suggestions and improvements

Not started. Items are grouped by area; nothing here is a known regression.

## Capability retrieval (planner)
- [ ] Turn on `orchestration.capability_retrieval` and compare traces (`retrieval`, `retrieval_shown`, `retrieval_of`, `retrieval_missed` on the planner span). Raise `capability_retrieval_families` if re-plans are frequent.
- [x] Follow-ups keep the previous plan's capabilities: the decomposer remembers them per session (bounded, in memory; `context["last_capabilities"]` overrides). Lost on restart.
- [ ] Embedding-based ranker (reuse the existing embedding model) if word matching falls back to the full list too often. Index capability id + description + parameter names per user; re-index on plugin install/remove/enable.
- [ ] Re-run `scripts/replay_capability_select.py` on new traces periodically; only 59 of 160 recorded plans were actually shortened.
- [ ] Send full parameter schemas only for the chosen capabilities and a one-line "also available" list for the rest.

## Document search (RAG)
- [ ] PDF text extraction on Android (docx and text only today). Needs a Dart or native library (e.g. pdfbox-android via the plugin channel) and a test on a real phone; skip encrypted and scanned PDFs with a reason. Remove `kPdfSupportNote` afterwards.
- [ ] "Append" option on the document upload API so files longer than 400 chunks can be indexed in parts.
- [ ] Try real PDF extraction on Linux (`pypdf` is not installed in this environment, so it is untested).
- [ ] Check real search relevance with the embedding model on real documents.

## Plugin settings and devices
- [ ] On reconnect the device applies the backend's saved settings even if a live `plugin.config` frame was refused; decide whether that is right.
- [ ] Linux device: a corrupt local settings file is skipped silently; surface it to the user.
- [ ] Android 10 and older: shared-folder writes depend on the existing storage permission; verify on an old device.
- [ ] Confirm the Linux native files plugin really reads `PAI_FILES_ROOTS` (the `;` separator is confirmed, the reading was assumed).

## Scheduling
- [ ] The planner can create duplicate schedules for one request (seen with two "Call mom" schedules). Dedupe in the planner or in `schedule.create`.

## App
- [ ] Flutter Help screen (the web Help page exists and is linked from Settings).

## Auto-update after a code fix (deferred: "step 4")
Goal: push a fix to git and have the server and every device pick it up without logging in to each one.
- [ ] **Server (Python):** a signed webhook on push (or a systemd timer) runs `git pull`, `uv sync`, restarts, then a health check, and rolls back to the previous version if the new one does not start. Only a pinned branch or tag, never "whatever is on main".
- [ ] **`pai-device` (Linux / server):** `pai-device self-update` checks a release channel (git tag or release), verifies a signature or hash, installs into a separate environment, restarts, and rolls back if it crashes on startup. Crash-loop detection so a broken version is not retried forever.
- [ ] **Linux Flutter app:** an updater (AppImage or similar). **Android app:** cannot update silently (Play Store or a prompted sideload); show "update available" and open the install.
- [ ] **Crash reports:** devices upload their traceback to the server on a crash so you (or an agent) can see what broke after an update.
- [ ] Broadcast `update.available` to connected devices when a release is published; each applies it on its own schedule (not while a transfer, watch or agent is mid-run).
- [ ] Extend the existing plugin release pipeline (`pai-check-plugin-versions`, `release-plugin` workflow, `pai-sync-versions`) to cover the runtime, not only plugins.

## Agents, watchers, transfers (built; follow-ups)
- [ ] Agents: delete old finished runs from the `agent_runs` table (kept forever today); a resumed run does not replay the one step that was cut off.
- [ ] Reopen prompt and floating button: try on a real phone (overlay layout, drag, the accessibility-service gesture block, "Open PAI" fallback when the app is swiped away).
- [ ] Floating button: Talk opens the app on the voice screen because Android only gives the microphone to a foreground app. Revisit with a foreground service.
- [ ] Watchers: only `pai-device` runs them. Add Android / Linux-Flutter support, an app screen (`GET /watches` exists), and decide whether `watch.create` should ask for approval. Clean up old finished watches in the database.
- [ ] Transfers: add a "send a file" button with a file picker in the app (today you ask PAI in chat). Folders (zip first), files over 1 GiB, transfer state is in memory (a server restart cancels what was in flight), relay copy not encrypted at rest.
- [ ] Transfers on the phone: re-login when the sign-in token expires mid-transfer, free-space check before receiving, confirm the Linux Flutter app's Files plugin id is `files`.
- [ ] Notify the user when an agent or watch needs them even if the app is closed (push for agent questions).

## Verification and housekeeping
- [ ] Run everything on a real phone and a live backend: restart backend, rebuild/reinstall the Android app, reinstall files 1.1.0, grant All files access, switch on "Index documents", restart the Linux agent.
- [ ] Stop any leftover Gradle daemon (`pkill -f GradleDaemon`).
- [ ] Rotate the exposed Docker Hub token.
- [x] Known failing tests: all fixed (stale memory test rewritten, model-name test, admin history cache, consent `conftest` import, leak tests, the Flutter Plugins/voice/chat goldens, analyzer clean). See CLAUDE.md "Tests" for what to avoid.
