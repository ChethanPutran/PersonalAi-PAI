# Data ops: the pure-code plan tools

The pure-code group of built-ins (PAI-BIP-009 section 4.1): no state, no model, no I/O, LOW risk, never ask.

| Module | What |
|---|---|
| `plugin.py` | declares the families: `PLUGIN` (`data_ops`: `data.select`, `text.format`) and `RENDER_PLUGIN` (`text_render`: `text.render_list`) |
| `handlers.py` | the capabilities, their parameter and result schemas, and the retrieval keywords |
| `select.py` | `data.select`: pick items out of a list result (`where` clauses with fixed operators, `sort_by`, `first`) |
| `format.py` | `text.format`: one text from a fixed `{name}` template and named values |
| `render.py` | `text.render_list`: a list result as plain text (moved from `pai.textlist`, which re-exports it for one release) |

- **Why.** A plan cannot pass a list into a text parameter or pick "the newest" item without the model writing logic;
  these tools do it in code (designs [PAI-ORCH-034](../../../design_docs/01_orchestration/dag_planner/data_dependent_plans.md)
  and [PAI-BIP-008](../../../design_docs/12_builtin_plugins/builtin_switching_and_text.md)).
- **Safety.** Templates may name only plain `{field}` placeholders (no attribute access, indexing or format spec); every
  limit is reported (`dropped`, `truncated`, `skipped`), never silent. `data.select` and `text.format` pass taint through
  (`planning/taint.py`); `text.render_list` output is untrusted. Plan-time checks are in `planning/data_ops.py`.

Tests: `.venv/bin/python -m pytest tests/dataops -q`.
