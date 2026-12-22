# pai-prompts

Versioned prompt templates for LLM applications, taken out of PAI so other projects can use them. Its only dependencies
are `jinja2`, `pyyaml` and `pydantic`, and it imports nothing from PAI (a test enforces this).

- **PromptRegistry**: loads Jinja2 templates from a folder, one file per version, with a `_meta.yaml` that says which
  version is current and which variables the template takes. A missing variable fails the render (`StrictUndefined`)
  instead of sending a half-empty prompt to the model.
- **Frozen mode** (production): a template is read once and kept; edits on disk are ignored until restart. In dev mode
  (`frozen=False`) edits are picked up on the next `get()`, and a file that changed without a version bump logs a warning.
- **Startup check**: `undeclared_variables(prompt_id)` lists the variables a template uses that its meta does not declare.
- **Shrinker** (`pai_prompts.shrink`): when a prompt does not fit the model's window, apply a fixed list of cutting steps
  in order until enough tokens are saved. Deterministic, no model call.

## Install

```bash
# from a checkout of the PAI repository
uv add --editable ../PersonalAi-PAI/packages/pai-prompts
# or straight from git
uv add "pai-prompts @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-prompts"
# or build a wheel
uv build packages/pai-prompts
```

## Folder layout

A prompt id is a dotted name; each dot is a folder level under the root:

```
prompts/
  chat/
    reply/                    # prompt id "chat.reply"
      _meta.yaml
      v1.0.0.j2
      v1.1.0.j2
  planning/
    goal_decomposition/       # prompt id "planning.goal_decomposition"
      _meta.yaml
      v1.0.0.j2
```

`_meta.yaml`:

```yaml
id: chat.reply
current: v1.1.0               # required: the version get() returns when none is asked for
variables:                    # every variable the templates read, with a short description
  user_message: what the user wrote
  history: earlier turns, oldest first
versions:                     # every version that may be loaded; get() refuses any other
  v1.0.0:
    date: 2026-01-10
    notes: first version
  v1.1.0:
    date: 2026-02-02
    notes: shorter instructions
```

The `versions:` entry of the loaded version is available as `template.meta`.

## Use

```python
from pai_prompts import PromptRegistry, PromptRegistryConfig

registry = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))

template = registry.get("chat.reply")                   # the current version
text = template.render(user_message="hi", history="")   # ValueError if a variable is missing
template.version, template.sha256                       # record these with the model call

registry.get("chat.reply", version="v1.0.0")            # a specific version
registry.current_version("chat.reply")                  # "v1.1.0"
registry.list_versions("chat.reply")                    # the versions: map

# At startup: fail now, not on the first request, when a template reads a variable its meta forgot.
for prompt_id in ("chat.reply", "planning.goal_decomposition"):
    if missing := registry.undeclared_variables(prompt_id):
        raise RuntimeError(f"{prompt_id} uses undeclared variables: {missing}")
```

Version choice, highest first: the `version=` argument, then `override_versions` in the config (for A/B tests:
`{"chat.reply": "v1.0.0"}`), then `current:`. A version that is not declared in `versions:` is an error; the registry never
falls back to another one.

`PromptRegistryConfig` is a plain pydantic model with no Jinja2 import, so you can put it in your own settings schema.
Importing `pai_prompts` loads the registry only when you first use `PromptRegistry`.

## Versioning workflow

Never edit a released template in place:

1. Copy the current file to a new version, e.g. `v1.2.0.j2`, and edit the copy.
2. Add `v1.2.0` under `versions:` in `_meta.yaml` (date, notes).
3. Set `current: v1.2.0`.
4. Update tests that check the rendered text.

The old version stays loadable (`get(..., version="v1.1.0")`), so you can compare or roll back by changing `current:`.

## Shrinking a prompt

```python
from pai_prompts.shrink import cut_block, cuts_summary, keep_last_lines, shrink

def render(state):                       # rebuild the whole prompt from its parts
    return template.render(history=state["history"], memory=state["memory"], goal=state["goal"])

def last_lines(st):
    new = keep_last_lines(st["history"], 4)
    return None if new == st["history"] else {**st, "history": new}

def short_memory(st):
    new = cut_block(st["memory"], 500, "[memory shortened]")
    return None if new == st["memory"] else {**st, "memory": new}

steps = [("last_history", "history", last_lines), ("memory_500", "memory", short_memory)]
result = shrink(state, steps, render, need_tokens=1200)   # the goal has no step, so it is never cut
prompt = render(result.state)
cuts_summary(result)                     # {"reached": ..., "tokens_before": ..., "cuts": ["history:last_history:-310"]}
```

Tokens are estimated at 4 characters each; pass `estimate=` with your own counter (for example a tokenizer) to change it.

## Tests

```bash
.venv/bin/python -m pytest packages/pai-prompts/tests -q
```
