# Documents: the built-in `documents` plugin

A service family (PAI-BIP-009) behind a user switch. Designs:
[PAI-BIP-004](../../../design_docs/12_builtin_plugins/documents_and_formats.md),
[PAI-BIP-005](../../../design_docs/12_builtin_plugins/document_uploads_index_and_attachments.md),
[PAI-BIP-006](../../../design_docs/12_builtin_plugins/document_ocr_and_ask.md).

| Module | What |
|---|---|
| `plugin.py` | the catalog entry (`documents_plugin_info`, the switch) and the family declaration (`PLUGIN`, family `document`) |
| `handlers.py` | `document.search` and the `OUTPUTS` of every `document.*` capability; wires in the tools below |
| `tools.py`, `ai_tools.py` | the format-agnostic `document.*` tools (list, create, read, write, summarize, index, ask, generate) |
| `service.py` | `DocumentService`: uploads, search over device-indexed files |
| `formats.py`, `tables.py`, `sheet_write.py`, `structure.py` | one format registry; totals computed in code; outlines |
| `uploads.py`, `attachments.py`, `index.py`, `ocr.py` | uploaded files, chat attachments, the on-request index, OCR |

- **Safety.** Stored and read text is untrusted data; questions about it go through `ask_about_untrusted`. Program files
  (`BLOCKED_EXTENSIONS`) are never stored; edits keep the previous version. OCR with the vision engine asks first, and every
  `document.generate_*` asks every time (outside service, costs money: HIGH risk in `security/risk/registry.py`).

Tests: `.venv/bin/python -m pytest tests/documents tests/generation -q`.
