# Text: `text.summarize`

A service family (PAI-BIP-009): it calls a model. `plugin.py` declares it (`PLUGIN`, family `text`, needs the `llm`
dependency, always offered, no user switch); `handlers.py` holds the capability and `summarize_long_text`, which
`document.summarize` reuses. Design: [PAI-BIP-008](../../../design_docs/12_builtin_plugins/builtin_switching_and_text.md).

- **What it does.** Summarizes, shortens or rewrites TEXT an earlier task produced (page text, a file read). `text` is
  normally a `$ref` to that task; the result is `{text, truncated, input_chars}`.
- **Long texts.** What one call reads follows the model. A longer text is read in up to 8 parts (`documents/structure.py`)
  and one more call makes one answer; what is still left out is said in `note` (PAI-ORCH-047, section 8.3).
- **Safety.** The text is untrusted data: it goes to the model through `pai.llm.guarded_call.ask_about_untrusted`
  (fenced, cut at what the model reads in time (`pai/llm/text_budget.py`, PAI-ORCH-047) and `note` says so, boundary markers escaped, answer through the response guard). The result is not on
  the taint allow-list, so a write that uses it asks the user again.
- **Not here.** The pure-code text tools (`text.format`, `text.render_list`) live in `pai.dataops`: they call no model.

Tests: `.venv/bin/python -m pytest tests/llm/test_guarded_call.py tests/orchestration/test_builtin_plugins.py -q`.
