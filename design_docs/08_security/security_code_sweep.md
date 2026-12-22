# Security Code Sweep

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-011 |
| Title | Sweep of `src/` for dangerous call classes, plus SSRF, path, JWT, CORS and secret-file checks |
| Module | [08 Security](README.md) |
| Status | Audit record (evidence, not a design) |
| Implementation status | Verified: greps and dynamic probes run 2026-12-11; each hit is judged below |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_matrix_results.md](authorization_matrix_results.md), [prompt_and_plugin_guards.md](prompt_and_plugin_guards.md), [authentication_and_tokens.md](authentication_and_tokens.md), [../12_builtin_plugins/README.md](../12_builtin_plugins/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/websearch/fetch.py`, `src/pai/documents/uploads.py`, `src/pai/transfer/service.py`, `src/pai/security/tokens/auth.py`, `src/pai/server/application.py`, `src/pai/prompts/registry.py` |

## 2. Problem Statement

Find vulnerability classes by pattern rather than by route: shell and code execution, unsafe deserialization, TLS verification off, string-built SQL,
template injection, archive handling, SSRF, token handling, CORS, secret files, rate limits and error leakage.

## 3. Method

`grep -rn` over `src/` (and `device/src` for secret files) for each pattern below; every hit read; behaviour probes run against the code
(SSRF guard with 37 URL forms, JWT edge cases and CORS through the in-process app).

## 4. Pattern sweep (Verified)

| Pattern | Hits in `src/` | Judgement |
|---|---|---|
| `shell=True`, `os.system`, `os.popen` | 0 | clean |
| `eval(`, `exec(`, `marshal`, `shelve`, `pickle` | 0 | clean |
| `yaml.load` / `unsafe_load` | 0 (config uses `safe_load`) | clean |
| `verify=False` | 0 | clean |
| `subprocess.run` | `plugins/versioning.py:250` `git` with a list, `cwd=root`, args from the release tool | safe (CI tooling, no user input) |
| `asyncio.create_subprocess_exec` | `observability/system_stats.py:156,176` (`nvidia-smi`, fixed args); `managed_servers/docker_provider.py:27` (argv list; names validated by `_SAFE`, secrets via a 0600 env file, not argv); `documents/ocr.py:89` (`tesseract <tmp>/page.<kind> stdout -l <language>`: temp dir 0700, extension and language validated before; env stripped); `voice/providers/espeak_tts.py:102` (text via stdin, voice name validated) | all safe: no shell, fixed or validated argv. Residual: `-l <language>` comes from the capability parameter; it is passed as one argv element, so it cannot add options |
| f-string SQL | `storage/migrations.py:90` (`ALTER TABLE {table} ADD COLUMN ...` from the constant `MIGRATIONS` list); `storage/sqlite_to_postgres.py:85` (`setval(pg_get_serial_sequence('{t.name}', ...))` from SQLAlchemy metadata); `memory/episodic.py:97`, `memory/long_term.py:86` (`PRAGMA table_info({table})` with constant table names) | safe: identifiers from constants, no request data; everything else uses SQLAlchemy bound parameters |
| Jinja | one `Environment` (`prompts/registry.py:60`), `StrictUndefined`, `FileSystemLoader`; `from_string(source)` only on template files loaded from `prompts/`; request text is passed as variables, never as template source | not sandboxed (`jinja2.Environment`, not `SandboxedEnvironment`) but it only compiles repository files. A write to `prompts/` is code execution; the registry is `frozen` in production. Low (defence in depth: use `SandboxedEnvironment`) |
| `zipfile`/`tarfile` | `documents/uploads.py:66` (docx text: member size checked before read), `documents/{formats,tables,sheet_write}.py` (read only, `BadZipFile` handled), `voice/providers/local_models.py:63-67` (model download: explicit zip-slip guard before `extractall`, archive removed after), `plugins/packager.py:199` (creates archives) | safe. Residual: xlsx/docx decompression bombs are bounded only by the 64 MB `file_size` header for docx; `read_workbook` limits were not measured |
| `httpx` outbound | search/maps/generation/voice providers and `websearch/fetch.py` | see section 5 |
| Secret handling in logs | `routes/devices.py:707-733` logs the first and last 8 characters of a rejected device-WS token (the tail is signature bytes); `routes/auth.py:183,197` logs login e-mail in clear (ISS-0102) | Low |

## 5. SSRF

### 5.1 `websearch/fetch.py` (Verified by running `check_url` on 37 URL forms, no network)

Refused: loopback (`127.0.0.1`, `localhost`, `localhost.`, `::1`, `::ffff:127.0.0.1`, `::ffff:7f00:1`), `0.0.0.0`, `::`, link-local/metadata
`169.254.169.254`, CGNAT `100.64.0.1`, RFC1918, decimal/hex/octal and short forms (`2130706433`, `0x7f.0.0.1`, `127.1`, `0177.0.0.1`), ULA
`fd00::1`, `fe80::1`, 6to4 `2002:7f00:1::`, `192.0.0.1`, `198.18.0.1`, broadcast, credentials in the URL, `ftp:`, `file:`, and parser tricks
(`127.0.0.1#@example.com`, `example.com\@127.0.0.1`, `%2f@`). `urlsplit` and `httpx.URL` agree on the host for every form tried (differences only where
`httpx` raises). Redirects are followed by hand with the same check on each hop, 5 hops, 512 KB, timeout (read: `_fetch`).

| ID | Finding | Evidence | Severity |
|---|---|---|---|
| S1 | `http://[64:ff9b::7f00:1]/` is ALLOWED: the NAT64 well-known prefix embeds `127.0.0.1` and `ipaddress.is_global` is true. On a network with a NAT64 gateway this reaches internal IPv4 hosts (`64:ff9b::a00:1` = 10.0.0.1) | run: `ALLOWED http://[64:ff9b::7f00:1]/` | Low (needs NAT64 on the server's network); fix: unwrap `64:ff9b::/96` and `2002::/16`, Teredo, and re-check the embedded IPv4 |
| S2 | `http://224.0.0.1/` (multicast) is ALLOWED although the module docstring says multicast is refused | run | Low (a TCP connect to a multicast address fails); fix the docstring or the check |
| S3 | DNS is resolved by `check_url` and again by `httpx`: a rebinding DNS answer defeats the check (documented in the module docstring) | `fetch.py:5-9`; not exploited (no network) | Medium; fix: connect to the checked IP with `Host`/SNI set, or use an `httpx` transport that re-validates the peer |

### 5.2 Other server-side fetches (read)

| Fetch | Guard | Judgement |
|---|---|---|
| `generation/service.py:231-250` `_download(url)` of a result link returned by the image provider | `https://` only, no redirects, size cap; no public-address check | Low: the URL comes from a configured provider; with a hostile OpenAI-compatible `base_url` it is a blind SSRF to any HTTPS host. Reuse `fetch.check_url` |
| `generation/service.py:373-395` Gemini redirects | host must equal the Gemini host, key dropped on redirect, https only | fine |
| `updates` (`pai_update.source.HttpSource`) | host allow-list (`allowed_hosts`), Ed25519 signed manifest, trusted keys file (`device/src/pai_update/crypto.py`) | fine in design; the package was not audited line by line |
| `managed_servers/remote_provider.py` | fixed provisioner URL + bearer token from config | fine |
| plugin artifacts | served from the server's own registry folder; `GET /plugins/artifacts/{path}` is login-only. Path handling in the route was not traversal-probed (see 8) | unverified |
| `voice/providers/local_models.py` model downloads | fixed hosts, zip-slip guard; no checksum | Low (supply chain) |

## 6. Paths and uploads (Verified by reading; `uploads.py`, `transfer/service.py`)

- Upload: the user-given name is cleaned (`clean_filename`: separators, control characters, `<>:"|?*`), kept as metadata only; the blob path is
  `<user dir>/<generated id>` (`uploads.py:247-253`), mode 0600; blocked extensions refused; size capped (MAX_FILE_BYTES); `Content-Disposition: attachment`,
  `nosniff`, `no-store` on download. No traversal found. Residual: the body is read whole (`await request.body()`) and the size check uses the declared `Content-Length`
  first, so a chunked upload without that header is limited only by memory (Low, authenticated).
- Transfers: server staging names are `<transfer id>.part` (`service.py:165`), received filename is cleaned before it is shown; the destination
  rules (folder allow-list, no overwrite, `0644` never executable) live on the device (`device/src/pai_device/transfer/handler.py`), not audited here.

## 7. JWT, CORS, rate limits, files, errors

| Topic | Result | Evidence |
|---|---|---|
| Algorithm confusion | `algorithms=["HS256"]` pinned; `none`, `HS512`, wrong key, expired all 401 | run, [authorization_matrix_results.md](authorization_matrix_results.md) 5.4 |
| `kid`, `jku`, `x5u` | ignored (no key lookup) | run |
| Secret fallbacks | none: `configure_jwt_secret` refuses a missing, placeholder or short secret; tests exist (`tests/security/test_jwt_secret.py`) | `auth.py:56-93` |
| Missing `exp` | accepted | run (F-SEC-A7) |
| Device token vs login token | login decode rejects `typ=device`; device decode needs `typ=device`; same key (ISS-0015) | `auth.py:273`, `device_scope.py` |
| Password hashing | bcrypt; the model enforces a minimum of 8 and a maximum (`string_too_long` at 5000 characters); 8 digits are accepted (length is the only rule) | run |
| CORS | allow-list from config (`localhost:3000`, `localhost:5173`), credentials true: an evil origin gets 400 with no allow header, `localhost:3000` gets its own origin echoed with credentials. `cors.enabled` is not read (ISS-0099) | run |
| Rate limiting | none anywhere (login, register, password, upload, chat) | run: 25 wrong logins; grep |
| Error messages | 500 bodies are `Internal Server Error`; login errors are uniform; 4xx details name the resource kind only. Device-WS error frames name the reason (`device_not_owned`) | run |
| Stored secrets | `.env` is mode 664 (group write, world read); `config/overrides.yaml` 600; `data/*.db` and the memory SQLite files 644/664 (they hold password hashes and memory); `data/documents`, `data/traces`, `data/crash_reports` 775. Upload blobs, crash reports, transfers and the device token file are 0600 in code | `stat` on the dev checkout; `chmod` calls grep. The server does not check or tighten `.env` or `data/` permissions (Low; a startup warning would do) |
| Security headers | none on HTML pages | run (F-SEC-A12) |

## 8. Not covered

`GET /plugins/artifacts/{path}` traversal probe (the route resolves inside the registry folder; not fuzzed), device-side sandbox and file rules (module 03), `pai_update` line by line, PostgreSQL, the memory safety layer (module 05), prompt injection effectiveness against a real model.

## 9. Findings summary

| ID | Severity | Finding |
|---|---|---|
| S1 | Low | SSRF guard allows NAT64 `64:ff9b::/96` addresses that embed private IPv4 |
| S2 | Low | multicast allowed; docstring says refused |
| S3 | Medium | DNS rebinding window between check and connect (documented) |
| S4 | Low | generation image download has no public-address check |
| S5 | Low | Jinja `Environment` is not sandboxed (templates are repository files) |
| S6 | Low | `.env` and `data/` created with group/world read; no startup check |
| S7 | Low | device-WS rejection logs 8 trailing token characters (signature bytes) |
| S8 | Low | chunked upload body read into memory before the size check |
| (cross) | High/Medium | unauthenticated WebSockets, case-sensitive e-mail admin escalation, reconcile, token revival: see [authorization_matrix_results.md](authorization_matrix_results.md) section 6 |

## 10. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial sweep | Deep audit pass |

## 11. References

`design_docs/12_builtin_plugins` for the web_search and generation designs.

## Change 2026-12-22 (low-severity batch)

ISS-0196: generated-image downloads refuse non-public addresses; the device WebSocket reject log no longer prints token characters.
