# CI Security Scanning

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-012 |
| Title | CI security scans: gitleaks, bandit, pip-audit as ratchets |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-14 / 2026-12-14 |
| Version | 1.0 |
| Related Documents | [security_code_sweep.md](security_code_sweep.md) |
| Related ADRs | none yet |
| Implementation References | `.github/workflows/security.yml`, `scripts/audit_ratchet.py`, `scripts/lint_baseline/{gitleaks,bandit,pip_audit}.json`, `tests/utils/test_audit_ratchet.py` |

## 2. Problem Statement

CI checked style, types, tests and commit messages, but nothing looked for committed secrets, insecure Python patterns or
vulnerable dependencies. PAI holds API keys, JWT secrets and device tokens, runs shell and plugin code and pins an old
FastAPI/Starlette, so these are real risks. Dependabot proposes updates but never fails a build.

## 3. Goals and Non-Goals

### Goals
- Fail a PR that adds a secret, a medium/high bandit finding or a new dependency advisory.
- Tolerate what exists (ratchet, same idea as `scripts/lint_ratchet.py`); fixing is never blocked.
- Re-run weekly, because an advisory can appear without a code change.

### Non-Goals
- Fixing the baseline findings here (see ISSUES). Image scanning (Trivy, Hadolint), CodeQL, SBOM/signing: later work.

## 4. Design

One workflow, `security.yml`, three required-status jobs:

- `gitleaks`: official image `ghcr.io/gitleaks/gitleaks:v8.30.0`, whole history, `--redact`, `--baseline-path scripts/lint_baseline/gitleaks.json`
  (27 historic hits: fake keys in tests, vendored `xterm.js`, the CI-only test encryption key, doc examples; the baseline holds fingerprints and redacted matches).
- `bandit` 1.9.4 over `src` and `device/src`, medium severity and up (`-ll`), baseline `bandit.json` (22 findings). Tests are not scanned.
- `pip-audit` 2.10.1 over `uv export --frozen` output (`--no-deps`). `scripts/audit_ratchet.py` compares the JSON report with
  `pip_audit.json` (`package -> advisory ids`; 46 advisories at first, 8 in 3 packages after the 2026-12-14 upgrade) and fails on an id not in it. `--update` refuses growth without `--allow-growth`.

## 5. Security Considerations

A baseline is a debt list, not an approval: never add to it to pass a build. A real secret found by gitleaks must be rotated; removing it from history is not enough.

## 6. Known Limitations

- The pip-audit baseline still holds 8 real advisories: chromadb 0.5.5 (3) and orjson (4), neither with a fixed version listed, and pytest 8.3.2 (1, dev only; the fix is 9.0.3, which needs a newer pytest-asyncio). The upgrade of fastapi 0.110.3 -> 0.168.0, starlette 0.37.2 -> 1.10.0, filelock and certifi removed the other 38. `torch` (local CPU build) cannot be audited.
- FastAPI 0.168 keeps an included router as one opaque `_IncludedRouter` entry in `app.routes`; tests that walk `app.routes` must read the router's own `routes` (`tests/task_events/test_confirmation_socket_route.py` did).
- The bandit baseline matches by code text, so moving a baselined line can reappear as new; re-baseline with the same command if it was moved unchanged.
- Gitleaks baseline fingerprints include the commit, so a history rewrite invalidates it.
- Triage of the bandit baseline (2026-12-14): five of the seven weak-hash findings (B324, sha1 used for ids and dedupe keys) were fixed with `usedforsecurity=False`. The other two, `documents/index.py` `chunk_id` and `documents/uploads.py` `_user_dir`, are left as they were: their hash is a stored id / folder name, so changing it (CodeQL also flags the user id there) needs a data migration, not an edit; `urlopen` in `code_review` now only accepts http(s) URLs (B310 stays listed, the check cannot see the guard). Accepted as they are: B104 bind-all defaults for containers, B108 default folders (not temp files), B314 XML parsing (both parsers already refuse entity definitions), B608 SQL built from `?` placeholders or schema table names, B613 the bidi-character detector regex, B701 Jinja for plain-text prompts, B103 chmod 755 on extracted folders.
- Regenerate: `bandit -q -ll -r src device/src -f json -o scripts/lint_baseline/bandit.json`; pip-audit: see the `scripts/audit_ratchet.py` header.

## 7. To do (not started)

Left over from the original tool list; each would be its own change and design note:

- Hadolint and Trivy on the five `docker/Dockerfile.*` and the built images, in `docker-backend.yml`.
- zizmor (workflow security) next to actionlint.
- Coverage reporting with `pytest-cov` (already a dev dependency): report only, no threshold at first.
- Testcontainers for Postgres and Neo4j integration tests.
- Schemathesis against the OpenAPI schema.
- Syft SBOM and Cosign signing, once images are published.
- CodeQL already runs (GitHub default setup); not part of `security.yml`.

## 8. Tests

`.venv/bin/python -m pytest tests/utils/test_audit_ratchet.py -q`
