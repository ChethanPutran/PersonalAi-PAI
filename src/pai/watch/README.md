# pai.watch — "tell me when my training finishes or breaks"

A **watch** is a small local check of a long-running job on one of the user's devices. The *device* evaluates it
(no LLM, nothing polled from the server); the server keeps the latest sample, answers "how is it going?" and
sends the push notifications.

```
"tell me when the training on my GPU server finishes or crashes"
   -> planner: watch.create {device, process, log}            (builtin capability, server)
   -> WatchService saves it, sends {"type": "watch.set", "watches": [...]} to the device (also on every reconnect)
   -> pai-device WatchRunner checks every interval_seconds    (device/src/pai_device/watch/)
   -> {"type": "event", "event": "watch.report", watch_id, condition, process, log, progress, matched}
   -> WatchService.apply_report: sample saved; finished|error -> push + watch removed from the device;
      ok->stalled -> one push; no report for 3 min -> "lost" push; older than expires_after_hours -> expired
"how is my training going?" -> watch.status -> "LLM training is running (up 3 h) · step 4200, loss 1.83 · log last written 20 s ago"
```

## What a watch can look at (`models.py`, mirrored on the device in `checks.py`)
* `process`: a pid, a program name and/or a part of the command line (matched on the device, never sent back).
  Exits after running = finished. Never found in 3 checks = error.
* `log`: a file. Only lines written AFTER the watch started are matched (history only feeds `progress`).
  `done_patterns`, `error_patterns` (default: Traceback, CUDA out of memory, ...), `progress_pattern` with named
  groups, `stall_seconds`. An error line beats "the process exited".
* No commands are ever run. Patterns are bounded (count, length, no nested quantifiers) and a check reads at most
  64 KB / 5000 lines.

## Safety
* Creating a watch on a device from OUTSIDE it needs that device's "remote use" switch (the same rule as any remote
  action, `remote_access_denial`); from the device itself it does not.
* The device re-validates every spec, and applies the Files plugin's folder rules to the log path (default: home,
  /tmp, /var/log, /mnt, /srv, /data; never ~/.ssh, ~/.aws, /etc, ...).
* Only the device a watch runs on can report on it; reports are size-bounded (`clean_sample`).
* `watch.*` can never be granted to an agent (`agent.tools.DENY_PREFIXES`): a watch outlives the run that made it.
* Watches are private to their owner (another user's id is a plain "not found").
* What leaves the device: counters, the user's progress values, and the ONE line that matched a done/error pattern.

## Reliability
* Saved in the `watches` table; reloaded at start; re-sent to a device when it reconnects.
* A finished/failed result is repeated every interval until the backend takes the watch off the device, so a report
  lost while the device was offline still arrives.

## Not yet
* Only `pai-device` (Linux / server) runs watches. Android/Linux-Flutter devices do not.
* The app has a Watches screen (Agents screen, eye icon): status, stop, remove and **Show log** (live while running, a snapshot of the file end once finished or failed). Ask PAI in chat to create a watch.
* `watch.create` is not behind a per-use approval prompt (it only reads what the user's folder rules allow and runs
  no commands); say if you want one.

Tests: `tests/watch/` (server + a real round trip with the device runner) and `device/tests/test_watch.py`.
