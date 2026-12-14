# Contributing

Thanks for helping with PAI. Read [`AGENTS.md`](AGENTS.md) first: it is the rule set for every
contributor (human or tool). Detail: [`docs/developer_guides/coding_standards.md`](docs/developer_guides/coding_standards.md).
Running everything from source: [`docs/getting_started/local-development.md`](docs/getting_started/local-development.md).

## Setup

```bash
uv sync --group dev
git config core.hooksPath .githooks
git config commit.template .gitmessage
```

`python` is not on the path; use `.venv/bin/python`.

## Workflow

1. Branch from the latest `main` (`git switch -c <type>/<short-name>`). Never push to `main`.
2. Make the change, with tests. Existing violations are tolerated by a ratchet, new ones fail.
3. Run the checks below, then open a pull request.

```bash
.venv/bin/python scripts/lint_ratchet.py ruff                       # no new lint findings
.venv/bin/python scripts/lint_ratchet.py format-new --base origin/main
.venv/bin/python scripts/lint_ratchet.py mypy                       # strict types (about 2.5 min)
.venv/bin/python scripts/run_tests_parallel.py                      # tests of the side(s) you changed
```

Frontend: `flutter analyze` and `flutter test` in `frontend/`.

## Commit messages and PR titles

[Conventional Commits](https://www.conventionalcommits.org), checked by
`scripts/check_commit_msg.py` (allowed types and scopes are listed there):

```
<type>(<scope>): <imperative description, lower case, no period, <=100 chars>
```

Merges are squash-only and the PR title becomes the commit message.

## Design record

Every feature or bugfix updates `design_docs/` in the same PR: a feature adds its design doc,
a bugfix adds the cause, change and proving test to the module doc and `ISSUES.md`. Then run
`python3 design_docs/validate.py`.

## Rules worth repeating

- Pydantic models for data across boundaries, `StrEnum` for fixed states, full type annotations.
- Capability calls only through `execute_action`; memory writes only through `MemoryGuard`;
  `device/` never imports `pai`.
- Never commit secrets (`.env`, tokens, device logins). Do not suppress lint findings.

Report security problems privately: see [`SECURITY.md`](SECURITY.md). By taking part you agree
to the [Code of Conduct](CODE_OF_CONDUCT.md).
