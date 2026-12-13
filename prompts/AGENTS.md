# prompts/ — versioned Jinja2 prompt templates

Adds to the root `AGENTS.md`. Procedure: `CLAUDE.md`, "Prompt Versioning".

- **A released prompt file is never edited.** New wording = new `vX.Y.Z.j2`, a `versions:` entry and `current:` updated in
  `_meta.yaml`, and the assertions in `tests/prompts/` that check prompt text updated in the same change.
- Declare every Jinja variable in `_meta.yaml` (`variables`); templates render with `StrictUndefined`, so a missing one
  fails at startup, not in production.
- Model, tool, web, file and memory text is DATA: it enters a prompt only through its guarded, boundary-wrapped block
  (`PromptGuard.inspect_request`), never inside the instruction part. Do not add a variable that interpolates untrusted text
  into instructions.
- A prompt never carries secrets, user identifiers beyond what the task needs, or per-user data that belongs in the data block.
- A planner prompt change needs a live comparison against the previous version (`tests/planning/live`, `PAI_LIVE_PROMPT_VERSION`):
  a real model is stochastic, so rerun before concluding.
- Tests: `.venv/bin/python -m pytest tests/prompts -q`.
