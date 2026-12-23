# 12 Built-in plugin families

| Field | Value |
|---|---|
| Document ID | PAI-BIP-000 |
| Parent | [Design index](../INDEX.md) |
| Audit status | Audited 2026-12-11 (source and tests read; tests run, see "Tests run") |
| Implementation status | Implemented (documents/xlsx/docx/OCR tests could not run here, see below) |

## Responsibilities

Capabilities the BACKEND itself provides, with nothing to install on a device. Each family is a `BuiltinPlugin` declaration
(`src/pai/orchestration/builtin_plugins.py`, documented in [capability routing](../01_orchestration/capability_routing.md): not
repeated here). Families that declare `info=` are **switched per user and off by default**; the router only offers their
capabilities to users who enabled them. Every service family has the same layout (PAI-BIP-009): `plugin.py` declares it,
`handlers.py` holds the capabilities, `README.md` describes it; `builtin_manifest` describes any family in the device-plugin
manifest format. This module covers the families `web_search`, `maps`, `notes`, `documents` (with OCR
and `document.generate_*`), `text`, and the provider contract they share.

## Packages

| Package | What it is | Switched per user |
|---|---|---|
| `src/pai/websearch/` | `web.search*`, `research.*`, `web.get_page_metadata`, `web.resolve_url`; six search providers; SSRF-guarded fetch | yes (`web_search`) |
| `src/pai/maps/` | ten `maps.*` capabilities; `osm` and `google` providers; pure geometry | yes (`maps`) |
| `src/pai/notes/` | ten `notes.*` capabilities; database or file store; `/notes` REST routes | yes (`notes`) |
| `src/pai/documents/` | format registry, spreadsheet tools, uploads, index, `document.ask`, OCR, chat attachments | yes (`documents`; the `BuiltinPlugin` id is `document`) |
| `src/pai/text/` | `text.summarize` | no (offered whenever a model router exists) |
| `src/pai/dataops/` | the pure-code tools `data.select`, `text.format`, `text.render_list` (`pai/textlist` re-exports it for one release) | no (always offered) |
| `packages/pai-providers/` (`pai_providers`) | standalone package: `ServiceProvider` contract, `ProviderError` / failure kinds, readiness, `ProviderChain`, `QuotaLedger`, probes ([pai_providers_package](pai_providers_package.md)) | n/a |
| `src/pai/common/provider.py` | PAI's `ServiceProvider` subclass (`.env` key naming and wording) | n/a |

## Documents

| Document | ID | Design status | Implementation status |
|---|---|---|---|
| [web_search](web_search.md) | PAI-BIP-001 | Approved (as built) | Implemented |
| [maps](maps.md) | PAI-BIP-002 | Approved (as built) | Implemented |
| [notes](notes.md) | PAI-BIP-003 | Approved (as built) | Implemented |
| [documents_and_formats](documents_and_formats.md) | PAI-BIP-004 | Approved (as built) | Implemented (xlsx/docx paths read, not run) |
| [document_uploads_index_and_attachments](document_uploads_index_and_attachments.md) | PAI-BIP-005 | Approved (as built) | Implemented |
| [document_ocr_and_ask](document_ocr_and_ask.md) | PAI-BIP-006 | Approved (as built) | Partially verified (OCR tests skipped here) |
| [provider_contract](provider_contract.md) | PAI-BIP-007 | Approved (as built) | Verified |
| [builtin_switching_and_text](builtin_switching_and_text.md) | PAI-BIP-008 | Approved (as built) | Verified |
| [builtin_layout](builtin_layout.md) | PAI-BIP-009 | Approved | Implemented 2026-12-15 (contract gaps listed, shrink-only) |
| [provider_auto_failover](provider_auto_failover.md) | PAI-BIP-010 | Approved (as built) | Implemented 2026-12-15 (phases A to C), 2026-12-16 (phase E: allowances, weighted strategy); D later |
| [pai_providers_package](pai_providers_package.md) | PAI-BIP-011 | Approved (as built) | Implemented 2026-12-22 (Verified) |
| [todo](todo.md) | PAI-BIP-012 | Approved | Part A built (chat and API); the screens are next |

"Verified" means I ran the named tests myself on 2026-12-11. See each document.

## Related ADRs

None specific to this module. [ADR-0001](../99_architecture_decisions/ADR-0001-design-docs-vs-docs-folder.md) governs these docs.

## Tests run

```
.venv/bin/python -m pytest tests/websearch tests/maps tests/notes tests/documents \
  tests/orchestration/test_builtin_plugin_gating.py tests/server/test_builtin_plugins_api.py tests/server/test_notes_api.py \
  -q -p no:cacheprovider
=> 111 passed, 4 skipped
```
The 4 skips are `tests/documents/test_ai_tools.py` (needs `docx`), `test_document_formats.py` and `test_spreadsheet_tools.py`
(need `openpyxl`) and `test_ocr.py` (needs `PIL`). Those packages are declared in `pyproject.toml` but were not installed in
this checkout's `.venv` (needs `uv sync`), so the xlsx/docx/OCR behaviour is audited by reading only. The generation
(`document.generate_*`) code belongs to the LLM/voice module and was not audited here.

## CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| URL readers fetch through `websearch/fetch.py` with an SSRF guard: public addresses only, every redirect hop checked | Confirmed | `fetch.py:34-62` (`_public`, `check_url`: http(s) only, no userinfo, every resolved address must be `is_global`), `fetch.py:92-103` (redirects followed by hand, each hop re-checked, max 5). I ran `check_url` on loopback, `::ffff:127.0.0.1`, link-local metadata, RFC1918, decimal and hex IPs: all refused. Caveat in ISS below (NAT64 prefix, DNS rebinding) |
| Spreadsheet text is written as TEXT; csv cells starting `= + - @` are prefixed `'` | Confirmed (csv run; xlsx read only) | `formats.py:219-227`; run: `'=HYPERLINK(1)`, `'+cmd`, `'-x`, `'@SUM` written with a quote, `-5` stays a number. xlsx: `sheet_write.py:55-62` forces `cell.data_type = "s"`; the xlsx test could not run (no openpyxl) |
| `BLOCKED_EXTENSIONS` (exe, sh, macro-enabled Office...) never stored | Confirmed, list is narrow | `formats.py:37-38`, enforced at `uploads.py:232` and `formats.py:610`. `py`, `js`, `php`, `svg`, `html` are accepted (served as attachment with `nosniff`, `documents.py:175-185`) |
| `maps` never reads a device's GPS | Confirmed | `maps/service.py:1,40-49` (positions are `{lat,lng}` or geocoded text); no import of devices, location or permission code in `src/pai/maps` (grep) |
| Built-in plugins are OFF by default per user | Confirmed | `capability_router.py:466-472` and `:697-705` (no user row = not enabled); `plugins/manager.py:177-199` (`is_enabled_for_user` returns False without a row); `tests/orchestration/test_builtin_plugin_gating.py::test_hidden_until_enabled_then_offered` |
| Notes: owner only, someone else's = 404, 403 `notes_plugin_disabled` | Confirmed | `api/routes/notes.py:18-25`, `notes/store.py:65-70`; `tests/server/test_notes_api.py` |
| `document.generate_*` ask first | Confirmed | `documents/ai_tools.py:182-203` (every generate cap has a `confirm` reason). They exist only when a generation service is configured (`:179`) |
| `document.ocr` asks first only with the `vision` engine | Confirmed | `ocr.py:279-294` (`requires_confirmation=bool(reason)`); engine is fixed at build time, so changing `ocr.engine` needs a restart |

## Gaps and not audited

- xlsx/docx/OCR/spreadsheet-tool tests skipped (missing packages): behaviour there is from reading code.
- `documents/tables.py` (366 lines) and `structure.py` were read for their contract, not line by line.
- `document.generate_*` service (`pai/generation/`), the vector store behind `DocumentIndex` and the files-plugin indexing on devices belong to other modules.
- No live provider calls were made (search, maps, arXiv, Semantic Scholar): provider mapping is checked only by the offline tests.
- Frontend Notes screen (`flutter test test/notes`) not run.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited; eight documents written |
