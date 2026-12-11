# Computer Control (agent side and contract)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-AGT-003 |
| Title | Computer control: the capability contract and how the agent perceives a screen |
| Module | [11 Agents and automation](README.md) |
| Status | Approved (as built) for the contract; one promised part not built (screenshot fallback) |
| Implementation status | Partially Implemented (agent-side formatter and prompt: Verified; device plugins not audited; vision/OCR fallback: Not Started) |
| Owner | Agents (device plugins: plugin system) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | **[src/pai/agent/COMPUTER_CONTROL.md](../../src/pai/agent/COMPUTER_CONTROL.md)** (the authoritative contract, linked and not copied), [react_agent_runtime.md](react_agent_runtime.md), [agent_tools_and_safety.md](agent_tools_and_safety.md), [vision_image_describe.md](../10_llm_and_voice/vision_image_describe.md), `src/pai/agent/COMPUTER_CONTROL.md` |
| Related ADRs | none yet |
| Implementation References | `src/pai/agent/computer.py`, `src/pai/agent/tools.py` (`CapabilityTool.run`), `prompts/agent/react/v1.2.0.j2` (COMPUTER CONTROL section), `plugin_registry/plugins/computer_control/1.0.{0,1,2}/{linux,android}/manifest.json` |

## 2. Problem Statement

Agents must act on a phone or desktop screen through small stateless device actions, while the planning and verification loop stays on the backend, and the model must see the screen in a form that fits a prompt.

## 3. Current Implementation

- **Contract.** One plugin id `computer_control`; the same capabilities on every platform: `computer.status|observe|click|long_press|type|key|scroll|swipe|apps.list|apps.launch|apps.foreground`
  (see the linked file for parameters, result shapes, normalized roles, risk and permissions). It reuses the `screen` and `input` permission resources; anything declaring `input` always asks.
  The manifests of all three registry versions list exactly these 11 ids for both `linux` and `android` (checked by reading the JSON, 2026-12-11).
- **Perception (`pai/agent/computer.py`).** `CapabilityTool.run` replaces the result of `computer.observe` with `format_observation(out)`: it decodes JSON-in-string fields from native plugins, walks the tree, keeps elements worth acting on or reading,
  and emits one line per element `[id] role 'label' (flags) @x,y WxH` within a 3300-character budget, adding a `[N more elements not shown]` footer; a screenshot is dropped with a note that the element list must be relied on; a missing tree is reported.
- **Behaviour rules.** `prompts/agent/react/v1.2.0.j2` carries the COMPUTER CONTROL section: observe first, act by element id, ids valid only for one observation, verify after acting, small steps, ask the user before destructive or sensitive actions, report a missing accessibility service. v1.2.0 adds the typing rule (click the field, then type without `element_id`; never repeat a call that failed as stale).
- **Safety.** There is no separate gate: `computer.*` calls are ordinary plugin capabilities, so the origin is `AGENT_AUTONOMOUS` and `input`/`screen` actions need on-screen approval and the device-side OS prompt ([agent_tools_and_safety.md](agent_tools_and_safety.md)).

## 4. Implementation Status

| Part | Status | Evidence |
|---|---|---|
| Agent-side observation formatter, JSON-string decoding | Implemented, Verified | `tests/agent/test_computer_observation.py` (7 tests) in the 204-test run: `.venv/bin/python -m pytest tests/agent tests/watch device/tests/test_watch.py tests/prompts/test_agent_react_prompt.py -q -p no:cacheprovider` |
| Prompt section | Implemented, Verified | `tests/prompts/test_agent_react_prompt.py` |
| Device plugins (Linux C++, Android Kotlin) | Not audited here (manifests only) | module 02 |
| "Vision/OCR fallback runs on the backend from `computer.observe` screenshots when the tree has no usable nodes" (COMPUTER_CONTROL.md, Server side) | **Not Started**: `format_observation` discards the screenshot and nothing sends it to `image.describe` or an OCR step | `src/pai/agent/computer.py` (screenshot branch), no caller of the vision path from `pai/agent` |

## 5. Known Limitations

- The contract file points to a spec at `.idea/components/computer_control.md`; that file exists in the working tree but `.idea/` is not tracked by git (`git ls-files .idea` is empty), so the reference breaks on a fresh clone. `computer.py` points to `src/pai/agent/COMPUTER_CONTROL.md`, which exists.
- No end-to-end test with a real device was run; `test_computer_observation.py` uses canned trees.
- CLAUDE.md says the COMPUTER CONTROL rules are in `prompts/agent/react` v1.1.0; the current version is v1.2.0 (`_meta.yaml`).

## 6. Tests

`tests/agent/test_computer_observation.py`, `tests/prompts/test_agent_react_prompt.py` (both passed, run above).

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited description | Design documentation system |
