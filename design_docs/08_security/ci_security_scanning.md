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

- The pip-audit baseline still holds 7 real advisories: chromadb 0.5.5 (3) and orjson (4), neither with a fixed version listed. History: 46 at first; the 2026-12-14 upgrade of fastapi 0.110.3 -> 0.168.0, starlette 0.37.2 -> 1.10.0, filelock and certifi removed 38, and pytest 8.3.2 -> 9.0.3 (with pytest-asyncio 1.5.0, pytest-cov 7.1.0, pytest-xdist 3.9.0 in the lock) removed the last one. chromadb 1.5.9 was tried on 2026-12-14 and reverted: it removed none of chromadb's advisories, added PYSEC-2026-311, and the main backend test job hung repeatedly in CI (30-minute cancellation on the Dependabot PR; three more runs stuck at `Tests (main)`), while the same tests passed locally. `.github/dependabot.yml` now ignores chromadb major bumps under the `pip` ecosystem; the 1.5.9 PR came from Dependabot's `uv` ecosystem, so this may not stop a repeat and should be checked. `torch` (local CPU build) cannot be audited.
- FastAPI 0.168 keeps an included router as one opaque `_IncludedRouter` entry in `app.routes`; tests that walk `app.routes` must read the router's own `routes` (`tests/task_events/test_confirmation_socket_route.py` did).
- The bandit baseline matches by code text, so moving a baselined line can reappear as new; re-baseline with the same command if it was moved unchanged.
- Gitleaks baseline fingerprints include the commit, so a history rewrite invalidates it.
- Triage of the bandit baseline (2026-12-14): the weak-hash findings (B324, sha1 used for ids and dedupe keys) are fixed: five with `usedforsecurity=False`, and the two that hash a user id into stored names (`documents/index.py` `chunk_id`, `documents/uploads.py` `_user_dir`) moved to sha256, with the upload folders renamed on load (`DocumentUploads._migrate_user_dirs`; chunk ids need no migration because a file's chunks are deleted by metadata before it is indexed again). `urlopen` in `code_review` now only accepts http(s) URLs (B310 stays listed, the check cannot see the guard). Accepted as they are: B104 bind-all defaults for containers, B108 default folders (not temp files), B314 XML parsing (both parsers already refuse entity definitions), B608 SQL built from `?` placeholders or schema table names, B613 the bidi-character detector regex, B701 Jinja for plain-text prompts, B103 chmod 755 on extracted folders.
- Regenerate: `bandit -q -ll -r src device/src -f json -o scripts/lint_baseline/bandit.json`; pip-audit: see the `scripts/audit_ratchet.py` header.

## 7. To do (not started)

Left over from the original tool list; each would be its own change and design note:

- Trivy scan of the BUILT images (vulnerable OS and Python packages inside the image) in `docker-backend.yml`; only the Dockerfile misconfiguration scan exists so far (section 8).
- Container tests: PostgreSQL and Neo4j are done with plain `docker run` fixtures (no `testcontainers` dependency); see `tests/storage/test_postgres_container.py` and `tests/memory/test_knowledge_graph_container.py` (PAI-MEM `memory_stores.md`).
- Schemathesis against the OpenAPI schema.
- Syft SBOM and Cosign signing, once images are published.
- CodeQL already runs (GitHub default setup); not part of `security.yml`.

## 8. Dockerfile and workflow scans (added 2026-12-14)

Two more jobs in `security.yml`:

- `dockerfiles`: Hadolint 2.16.1 on each `docker/Dockerfile.*` (config `.hadolint.yaml`: a warning fails; DL3008 apt pins and DL3066 non-numeric user are ignored globally with reasons; DL3013 and DL3025 are ignored inline where the shell form or lower bounds are on purpose) and `trivy config` 0.58.1 on `docker/` (HIGH and CRITICAL; `.trivyignore.yaml` lists AVD-DS-0002 for the postgres image only).
- `workflows`: zizmor 1.33.1, offline, `--min-severity low`, config `.github/zizmor.yml`. Tag pins are accepted for actions (Dependabot keeps them current). Fixed: `${{ github.base_ref }}` spliced into scripts (now env), checkouts without `persist-credentials: false`, `update-tests.yml` without `permissions`.
- Left on purpose (listed in `zizmor.yml`): `dangerous-triggers` for `docker-backend.yml` only (`workflow_run` only after `tests` passed on main, builds the tested commit). The other two exceptions of the first version are gone (ISS-0306): `release-components.yml` no longer splices values into scripts, and `release-plugin.yml` no longer restores a pip cache.
- Not done: scanning the built image contents with Trivy (needs the torch-sized build in CI), Syft SBOM and Cosign.

## 9. Coverage report

`tests.yml` runs the main backend part with `--cov=pai` and writes a markdown table (least covered files first) and the total to the job summary (`[tool.coverage.run] relative_files` keeps paths short). Report only, no threshold: use it to find thin spots in authorization, consent and the device scope before choosing a floor.

## 10. PostgreSQL container tests (added 2026-12-14)

PostgreSQL is the production default, but only DDL text was tested before. `tests/storage/test_postgres_container.py` starts `postgres:16-alpine` (the image of `docker/Dockerfile.database`) with plain `docker run` on a random localhost port, waits for TCP readiness (`pg_isready -h 127.0.0.1`: the image first runs a socket-only temporary server) and checks: schema creation, `upgrade_schema` twice, `Database.health()` (no password in it), and `copy_sqlite_to_postgres` (rows, counts, a second copy refused). It skips itself when Docker is not usable and always removes the container. No new dependency (the `testcontainers` library was not needed). Not covered yet: Neo4j.

## 11. Tests

`.venv/bin/python -m pytest tests/utils/test_audit_ratchet.py tests/storage/test_postgres_container.py -q` (the second needs Docker)

## 12. Remaining advisories checked 2026-12-22 (ISS-0302)

The baseline (`scripts/lint_baseline/pip_audit.json`) has chromadb (3), orjson (4) and pillow (1). OSV lists no fixed version for any: chromadb 1.5.9, orjson 3.13.0 and pillow 13.0.0 are the latest releases and the advisories name them as `last_affected`. The lock is already on the newest of each, so nothing can be upgraded; re-run `pip-audit` when a release appears.

## 13. Changes on 2027-01-02

- The type ratchet installs `types-regex` with `mypy`; without it every pull request failed on `import regex` (ISS-0551).
- The unused ChromaDB server left `docker/docker-compose.yml` (ISS-0550). The `chromadb` library advisories of section 12 stay in the baseline: PAI uses the embedded store.

## 14. Dependabot alerts read 2027-01-02

Eleven open alerts on `main`, three packages.

- **Pillow** (CVE-2026-137940, `ImageMath`; PAI does not call it): 13.1.0 came out that day and is outside the affected range. Locked, and removed from the baseline.
- **orjson** (4, one critical): still unfixed in 3.13.0, the newest. In the installed packages only chromadb's HTTP client and server call it (`chromadb/api`, `chromadb/server`); PAI runs the embedded `PersistentClient`, so no request data reaches it. PAI's own code does not import it.
- **chromadb** (6 entries for 3 advisories, two critical or high per manifest): all are about its authenticated HTTP server (authorization, `trust_remote_code` through the API). PAI runs no such server (ISS-0550). No fixed release.

Re-read when either package releases, or before anything starts a chromadb server or imports orjson.

