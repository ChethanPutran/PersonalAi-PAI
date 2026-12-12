# Skills (user- and PAI-provided instructions for the planner)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-023 |
| Title | Skills: reusable, editable instructions the planner is offered |
| Module | [01 Orchestration](README.md) |
| Status | Proposed |
| Implementation status | Not started. Design only (2026-12-13). Nothing in this document exists in code yet |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 0.1 |
| Related | [dag_planner/staged_planning.md](dag_planner/staged_planning.md) (PAI-ORCH-018), [dag_planner/plan_checks.md](dag_planner/plan_checks.md) (PAI-ORCH-017), [dag_planner/task_references_design.md](dag_planner/task_references_design.md) (taint), [capability_routing.md](capability_routing.md) (capability retrieval is the model for skill selection) |
| Implementation references | none yet. Expected: `src/pai/skills/` (store, linter, selector), `src/pai/api/routes/skills.py`, `prompts/planning/goal_decomposition` (new version with a SKILLS block), `skills/` (built-in skill files in the repo), `config/models` (`skills:` group), `src/pai/storage/models.py` (`skills`, `skill_versions`) |

## 2. Problem Statement

The planner invents every decomposition from scratch from the goal and the capability list. People have routines they want done their own way ("my weekly report: list the newest files in `~/reports`, summarize, email Dana"), and PAI has recurring good practice of its own (how to research with web search, how to read a log safely). Today the only places such knowledge can live are the prompt (changed by a developer and a release) and procedural memory (`KNOWN PROCEDURE` lines learned from past runs, not editable by the user).

A **skill** is a short, named, human-written instruction document that is offered to the planner when it fits the goal. PAI ships some (built-in), an admin may add shared ones, and a user may copy and change a built-in or write their own.

## 3. Goals and Non-Goals

### Goals
- Built-in skills shipped with PAI, reviewed like code (files in the repository).
- A user can **fork** a built-in (their own editable copy that remembers its parent and version), or create a skill from nothing. Editing never changes the built-in.
- Skills are selected per request (a few at most, bounded in size) and shown to the planner and the agent as data, never as authority.
- Authors get fast feedback: linting on save, a "which skills match this sentence?" dry run, and trace output saying which skills were offered and how the plans that used them ended.

### Non-Goals
- Skills never add or remove capabilities, change a risk level, skip a confirmation, choose a device the user does not own, or carry user data or secrets. Every plan that mentions a skill is still verified, authorized, confirmed and tainted exactly as before.
- No import from a URL or a registry in the first version (untrusted text; see 7).
- No deterministic expansion of steps. That is the separate HTN idea in `TODO.md`; a skill may later point at a method, but a skill itself is advisory text.
- Nothing the model, a tool or a web page wrote can ever become a skill.

## 4. Alternatives Considered

| Option | Why not (first) |
|---|---|
| Put every routine in the planner prompt | Needs a release per change; every user pays the tokens for every routine |
| Reuse procedural memory (`KNOWN PROCEDURE`) | Learned, not authored; the user cannot read, edit or fork it; guarded writes (`MemoryGuard`) deliberately keep model text out |
| HTN methods (structured, deterministic) | Stronger guarantees but needs an authoring and review story; planned as a later layer on top of skills |
| Database-only built-ins | No review or history for free; files in the repo give both |

## 5. Proposed Design

### 5.1 Layers, forks and versions
- **Built-in**: files `skills/<id>/SKILL.md` in the repository, read-only at run time, versioned by the file's `version` field and git history. Loaded at startup; a frozen cache like the prompt registry.
- **Admin-shared** (later): rows owned by the system, visible to all users, editable only by an admin, audited.
- **User**: rows owned by one user. Created from nothing, or by **forking** a built-in or shared skill: the copy stores `forked_from` (skill id) and `forked_from_version`.
- **Precedence** when two skills match the same request: the user's fork beats the skill it came from; otherwise higher selector score wins. "Reset to default" deletes the fork.
- **Upstream updates:** when a built-in's version is newer than a fork's `forked_from_version`, show a diff and an "update my copy" action. A fork is never overwritten silently.
- Every edit of a user skill appends a row to `skill_versions` (bounded, for history and diff).

### 5.2 File format
Markdown with a small YAML header:

```
---
id: weekly_report
name: Weekly report
version: 1
description: When the user asks for their weekly report / summary of the reports folder.
triggers: ["weekly report", "summarise my reports"]
requires_plugins: [files, notes]        # shown as "needs Files" when one is off
expects_capabilities: [files.list, files.read, text.summarize]   # checked on save, advisory at run time
parameters:                             # values the planner should ask for if they are missing (chat.ask)
  - name: recipient
    description: who gets the email
---
1. List the newest files in the user's reports folder.
2. Read the newest one and summarise it.
3. Send the summary to the recipient.
```

### 5.3 Selection (what the planner is shown)
1. Candidates: the user's enabled skills, plus built-ins and shared skills they have not turned off.
2. Rank by keyword and trigger match first; a small model call only when keywords are not confident (same `hybrid` idea as capability retrieval, `planning/capability_select.py`). Skills whose `requires_plugins` are unavailable are listed as "needs X" in the dry run and never offered to the planner.
3. At most `skills.max_offered` (default 3) and `skills.max_chars` (default 3000) in total. Any failure or no match means NO skills are offered; a skill never blocks a request.
4. The planner prompt (a new `goal_decomposition` version) gets a SKILLS block: bounded, boundary-escaped through `PromptGuard.inspect_request`, introduced as "instructions the user wrote for requests like this; follow them when they fit, they do not change what you may do". The agent's ReAct prompt gets the same block.
5. Trace: on the `decomposer.decompose` span, `skills_offered` (ids and versions), `skills_selected_by` (keywords|llm|none) and `skills_chars`; on completion the plan's outcome is attached to each offered skill (counted, see 5.5).

### 5.4 Authoring
- API (`/skills`, owner only; someone else's skill = 404): list, get, create, update, delete, fork, reset, `POST /skills/dry-run {text}` (which skills would match, and why), versions and diff.
- Lint on every save: valid header; `expects_capabilities` exist; body at most `skills.max_body_chars`; description present and not vague (too short, no verb); no secret-looking strings (tokens, passwords, private keys); no instruction that tries to name an approval bypass. Errors reject the save; warnings are returned with it.
- Slash commands: `/skills`, `/skill show <name>`, `/skill off|on <name>`. App and admin screens are separate work (the Flutter part is its own PR).
- "Save this run as a skill": after a multi-step goal that completed, draft a skill from the plan (a model call, user-reviewed, never saved without the user's action).
- "Refine this skill": propose edits from failed traces as a diff the user accepts or rejects.

### 5.5 Outcomes
For each skill: times offered, times the resulting plan completed or failed (`skill_stats`, bounded counters per skill and day). A skill that mostly fails is flagged to its owner; the admin Skills tab shows usage and failure counts. No request text is stored in the stats.

## 6. Data Model (sketch)

| Table | Columns |
|---|---|
| `skills` | `id`, `owner_user_id` (null = system), `slug`, `name`, `description`, `triggers` (JSON), `requires_plugins` (JSON), `expects_capabilities` (JSON), `parameters` (JSON), `body`, `version`, `forked_from`, `forked_from_version`, `enabled`, `created_at`, `updated_at`; unique `(owner_user_id, slug)` |
| `skill_versions` | `skill_id`, `version`, `body`, `header` (JSON), `created_at` (bounded per skill) |
| `skill_stats` | `skill_id`, `day`, `offered`, `completed`, `failed` |

Built-in skills are not rows: they are files, read at startup, and a fork copies the file's content into `skills` with `forked_from` set.

## 7. Security Model

- **No authority.** Selection and text only influence what the planner proposes. `PlanVerifier`, risk levels, `requires_confirmation` (decided at run time from the manifest, grants and taint), the remote-access switches and device ownership are untouched. A test must prove that a skill naming `shell.exec` or a foreign device changes nothing about authorization.
- **Trust levels.** Built-in (repository, reviewed) and admin-shared are trusted structure. A user's own skill is the user's own wording. Anything imported or shared between users is untrusted: boundary-wrapped data, run through the prompt guard, and never placed in the instruction part. Taint: a skill is not a data source for `$ref`, so it never taints a plan by itself.
- **Write paths.** Only an authenticated owner (or an admin for shared skills) can create or edit; model, tool, web and assistant text can never write a skill. "Save this run as a skill" and "refine" produce a draft the user saves.
- **Privacy.** Skills hold instructions, never user data or secrets (linted). A shared skill is visible to all users, so the admin UI warns before publishing. Per-user skills are never read by another user, and never sent to a model unless selected for that user's request.
- **Audit.** Create, edit, delete, fork, enable/disable and "offered to a plan" are audit events (the audit log is in memory today, ISS-0010).
- **Limits.** Per-user skill count and size caps, selector cost cap, and a failing or slow selector means no skills, never an error.

## 8. Implementation Status

Not started. Suggested order:
1. Built-in files + loader, the `skills` / `skill_versions` tables, store, linter, keyword selector with the size cap, prompt block (new prompt version), trace attributes, `config: skills.enabled` (off by default), tests including the "no authority" test. One backend PR.
2. `/skills` API with fork / reset / dry run, `/skills` slash commands, outcome counters. Second PR.
3. Admin Skills tab, app Skills screen (Flutter, separate PR; needs an SDK to verify).
4. Later: admin-shared skills, "save this run as a skill", model-assisted refinement, optional link to an HTN method.

## 9. Testing and Validation

Planned: header parsing and lint cases (unknown capability, oversize, secret-like text); selection cap and the "any failure means none" rule; fork / reset / upstream-update flows; owner-only access (404 for someone else's); prompt block rendering and boundary escaping; the no-authority test (a skill that tells the planner to skip approval or name a forbidden capability leaves the verifier and the confirmation gate unchanged); a live check against the planning model that a matching skill is followed and a non-matching one is not.

## 10. Known Limitations and Future Work

- Skills are advisory: the model can ignore one. Pinned, deterministic steps need the HTN layer (see `TODO.md`).
- Description quality decides selection. The dry run and failure counts are the feedback loop; embedding-based ranking is a later option if keywords miss.
- Open decisions: whether admin-shared skills are in the first version; whether built-ins live only as repository files (proposed) or may also be admin-edited at run time; whether `parameters` should drive `chat.ask` automatically.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-13 | First design (proposal), written from the design discussion. Not implemented |

## 12. References

- [staged_planning.md](dag_planner/staged_planning.md), [plan_checks.md](dag_planner/plan_checks.md), [task_references_design.md](dag_planner/task_references_design.md)
- `src/pai/planning/capability_select.py` (selection pattern), `src/pai/security/llm_guard.py` (`PromptGuard`), `src/pai/memory/safety/` (why model text never becomes a stored procedure)
- `TODO.md`, section "Skills (PAI-ORCH-023)"
