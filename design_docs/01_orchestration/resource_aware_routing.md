# Resource-Aware Routing (shadow-mode scorer)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-016 |
| Title | Scoring devices by their reported resources, in shadow mode first |
| Module | [01 Orchestration](README.md) |
| Status | Approved (decisions below confirmed by the owner 2026-12-11) |
| Implementation status | Implemented in shadow mode only (tests: `tests/orchestration/test_resource_scoring_shadow.py`): the scorer RECORDS what it would pick; it never changes the routing. Real ranking (`on`) is deliberately not implemented |
| Owner | Orchestration |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.4 |
| Related Documents | [capability_routing.md](capability_routing.md), [../03_device_management/resource_reporting.md](../03_device_management/resource_reporting.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/orchestration/resource_scoring.py` (`score_device`, `score_candidates`, `ShadowLog`), `device_selector.py` (`_shadow`, `note_outcome`), `executors/device.py` (`in_flight_count`), config `orchestration.resource_routing`, route `GET /system/routing/shadow`, call sites `tasks/manager.py` and `orchestration/orchestrator.py` (`execute_action`) |

## 2. Problem Statement

The router ranks eligible targets by preferred device, then a static device-type heuristic. Devices now report CPU, memory,
battery and network figures ([PAI-DEV-021](../03_device_management/resource_reporting.md)), so a smarter choice is possible. Switching
routing to use them blind could send work to a worse device. We first need evidence: how often a choice exists at all, how often a
resource score would differ, and whether the router picked stressed devices.

## 3. Goals and Non-Goals

Goals: score the eligible targets from reported figures; record the scorer's pick beside the router's pick on every free choice;
measure agreement, data coverage and outcomes; change nothing about routing.
Non-goals (this version): acting on the score, a chart or history of the figures over time, manifest hints (`needsGpu`, `minMemoryMb`), hysteresis, persisting decisions in a
table, per-user views.

## 4. Decisions (owner, 2026-12-11)

1. `config.yaml` ships with `orchestration.resource_routing: "on"` (quoted: bare `on` is a YAML boolean; the code default is `off`). Before the switch, `scripts/compare_resource_routing.py` replayed 2000 seeded synthetic decisions: the scorer replaced the router's pick in 43% and cut poor picks (saturated CPU, starving memory, dying battery, hot, 3+ tasks) from 1020 to 582. That is a model of the policy, not field data; the live `GET /system/routing/shadow` figures (agreement, stressed_choice, outcomes) remain the check, and `shadow` is the one-line rollback.
2. Decisions are kept in a bounded in-memory ring buffer (last 500) plus the trace; no new table.
3. A decision where a device was pinned (preferred device, user or agent choice) is NOT a free choice: it is skipped for scoring and only counted.

## 5. Design

**Modes.** `orchestration.resource_routing: off | shadow` (restart to apply; not in the live-reload groups). `on` does not exist yet.

**Where.** `DeviceSelector.select`, after it has taken `targets[0]`; both call sites (`TaskManager`, `TaskOrchestrator.execute_action`)
are covered. The shadow step is wrapped in try/except and is pure computation: a failure or a slow scorer can never change or delay
the real choice.

**When it scores.** Only when there are two or more targets and no preferred device. Other decisions only bump counters
(`single_target`, `pinned`), which also answers "how often is there a choice at all?".

**The scorer** (`resource_scoring.score_candidates`, pure, never excludes a device). Higher is better. Rules (weights in one dict):
CPU headroom (or load per core); memory available fraction; battery below 20% and not charging, or power saver; thermal severe or
critical; metered network; round trip to PAI; tasks in flight on that device (`DeviceExecutor.in_flight_count`, read from its existing `_in_flight` map: counts PAI's own
tasks and is exact where a 20-second-old CPU reading is not; no separate tracker class); the requesting device is a candidate (small bonus). A device with no
sample, or a stale one (older than 90 s), scores neutral and is flagged `no_data`. Every score carries its reasons.

**Recorded per free decision** (span attributes on `selector.select` and a ring-buffer record): capability, candidates with score
and reasons, router pick, scorer pick, `agrees`, `no_data` count, and later the outcome (success, error code, run time) attached when
the task finishes. The ring buffer is bounded so `tests/leaks` stays green.

**Reading it.** `GET /system/routing/shadow` (admin): counters, agreement rate, data coverage, most common disagreement reasons and the
last decisions. Individual decisions also show in Traces. The admin Devices tab has a "Routing: resource scorer" card above the device
table (`static/js/shadow_routing.js`, `views/devices.js`): headline figures with a plain-language tooltip each, the penalties the
router's picks carried, and the last 10 free decisions (router pick, scorer pick, same or differs, outcome). It says "Off" when the
mode is `off` and "No decision with a real choice" while there is none.

**What shadow data can and cannot show.** It cannot prove the other device would have done better. It can show agreement, how often
the router chose a stressed device when a clearly better one existed, and whether score correlates with run time or failure.

## 6. Exit criteria before real ranking

A few hundred free decisions with fresh data for every candidate; the disagreements read and sensible; the "router chose a stressed
device" rate high enough to matter. Then add hysteresis (no flapping or stampedes onto the idlest device) and manifest hints behind a
new mode. If free decisions turn out to be rare, stop here.

## 6a. Acting on the score: `resource_routing: on` and `needsGpu` (2026-12-12, ISS-0245)

The exit criteria above still gate turning this on in `config.yaml` (it ships as `shadow`). The mode exists so the owner can switch it on once the shadow numbers are good: `orchestration.resource_routing: on` (restart to apply).

- **When it acts** (`DeviceSelector._shadow`, one code path with shadow mode): only on a FREE choice (two or more distinct devices, none pinned), and only when the scorer's best device is a different one, BOTH it and the router's pick have fresh data (a device that reported nothing is unknown, not worse), and the best scores at least `ACT_MARGIN` (10 points) better. Otherwise the router's order stands. The replacement is always one of the targets it was handed: it never invents or excludes a device. A scorer failure keeps the router's pick.
- **`needsGpu`**: a capability may declare `needsGpu: true` in its manifest (models + JSON schema). The task manager then passes `needs_gpu=True` to the selector (only then, so other selectors are untouched) and the scorer weighs GPUs for that choice: `gpu_present` +20, `gpu_idle`/`gpu_busy` up to +/-25 from the least busy GPU, `no_gpu` -60 for a device that reports and has none. A device with no data is neutral. GPUs are ignored for every other capability.
- Records carry `acted`; `GET /system/routing/shadow` summaries count `acted`.
- **`minMemoryMb`** (2026-12-13, ISS-0261): a capability may declare the free memory it needs (MiB). The task manager passes `min_memory_mb` to the selector only when declared, and the scorer gives `memory_short` (-50) to a device whose latest fresh report shows less AVAILABLE memory (bytes); enough memory earns nothing, a device with no fresh report is unknown, not worse, and nothing is ever excluded. It differs from the general `memory_*` rule, which looks at the free FRACTION: a 4 GiB device and a 64 GiB device both 50% free look the same to that rule.
- **What was reviewed and deliberately not built (ISS-0261).** *Expiry of capability data*: presence already expires (a device with no connection and no heartbeat for 90 s is marked offline and no longer offered, `STALE_PRESENCE_SECONDS`), resource samples go stale after 90 s and are then ignored (`STALE_AFTER_SECONDS`), and plugin install state is reconciled every 60 s. *Expiry of reported permissions*: a permission report is timestamped (`permissions_reported_at`), but turning an old `denied` into "unknown" would make the router stop blocking something the user denied, so a stale denial is kept; the device and the OS still check. *Hysteresis*: `ACT_MARGIN` (the scorer must be 10 points better) is the damping; a separate memory of the last pick is not built.

## 7. Risks

Stale or missing data (neutral, counted); stampede onto one idle device (later: in-flight counter + hysteresis); privacy (figures stay
on the server and are never put into a prompt).

## 8. Implementation Status and Verification

Built as designed, with these details:
- **Pinned** means `preferred_device` was given (agent or user chose a device). **Single target** means fewer than two distinct
  devices. Both only bump counters (`decisions`, `single_target`, `pinned`); the others are `scored`, with `agree` / `disagree`,
  `some_no_data` / `all_no_data` and `stressed_choice` (router pick carries a penalty and the scorer's best is at least 15 points
  better).
- **Agreement** counts ties as agreement (the router's order stands when scores are equal).
- **Outcome** is linked by the task spec id after `submit` returns (`TaskManager.run`, `execute_action`); a task that is not awaited
  (`wait=False`) records what `submit` returned, not the final result.
- The requesting device (`context.source_device_id`) gets a small bonus when it is itself a candidate.
- Counters reset on restart (the ring buffer and counters are in memory by decision 2).

Verification: `node --test tests/admin/js/shadow_routing.test.mjs` (figures, names, rows, empty summary) and the card rendered in headless Chrome against
a mocked API for the shadow, empty and off states (not against a live backend with real devices).
`.venv/bin/python -m pytest tests/orchestration/test_resource_scoring_shadow.py -q` (rules, neutral missing/stale data,
bounded log, the chosen target identical with shadow `off`/`on` and with a scorer that raises, pinned/single skipped, outcome link,
executor in-flight count, admin-only endpoint).

## 9. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 1.0 | Created (design and decisions) |
| 2026-12-11 | 1.1 | Shadow mode built; section 8 records the as-built details |
| 2026-12-11 | 1.2 | Admin card for the shadow data added to the Devices tab |
| 2026-12-11 | 1.3 | Card restyled (padding, mode chip, figure tiles with a tone, penalty chips, outcome and difference chips, wrapping penalty column); no data or behaviour change |
| 2026-12-12 | 1.4 | `resource_routing: on` and the `needsGpu` rule | ISS-0245 |
| 2026-12-13 | 1.5 | `minMemoryMb` rule; review of capability/permission expiry and hysteresis (not built) | ISS-0261 |
