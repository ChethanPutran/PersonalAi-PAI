### Git Branching and Pull Request Workflow

All development must follow a feature-branch-based workflow.

**`voice-enabled-features` is the integration branch. Direct commits and pushes to this branch are strictly prohibited. All changes must be integrated through Pull Requests.**

#### 1. Before Starting Any Task

Before implementing a new feature, bug fix, enhancement, or refactoring:

1. Check the current working tree.
2. Preserve any existing uncommitted changes. Never discard or overwrite work belonging to another task.
3. Fetch the latest remote references.

```bash
git status
git fetch origin
```

#### 2. Create a Feature Branch from the Latest Integration Branch

Every task must start from the latest `origin/voice-enabled-features`.

```bash
git switch --no-track -c feat/your-feature-name origin/voice-enabled-features
```

Use an appropriate branch prefix:

- `feat/` – New functionality
- `fix/` – Bug fixes
- `refactor/` – Code restructuring
- `perf/` – Performance improvements
- `docs/` – Documentation
- `test/` – Tests
- `chore/` – Maintenance and tooling
- `build/` – Build and dependency changes
- `ci/` – CI/CD changes

Use a unique branch name for each task. If the branch already exists, inspect its state before reusing it. Never silently overwrite an existing branch.

#### 3. Development and Commits

- Perform all implementation and commits on the task-specific feature branch.
- Keep changes focused and avoid mixing unrelated tasks.
- Follow the existing project architecture, coding conventions and patterns.
- Add or update tests for the behavior being changed.
- Run the relevant tests and validation commands before raising a PR.
- Use Conventional Commit messages.

Example:

```bash
git add <relevant-files>
git commit -m "feat(plugins): add plugin health monitoring"
```

Do not use `git add .` blindly. Inspect the changes and stage only files belonging to the task.

#### 4. Push the Feature Branch

```bash
git push -u origin feat/your-feature-name
```

Never push directly to `voice-enabled-features`.

#### 5. Create a Pull Request

Create a Pull Request with:

- **Base branch:** `voice-enabled-features`
- **Compare branch:** Your feature branch

PR requirements:

- Use the repository's Conventional Commit title format: `type(scope): description`.
- Explain what changed and why.
- Include relevant testing performed.
- Mention any breaking changes, configuration changes or migration requirements.
- Link related issues when applicable.

#### 6. Review and Merge

- Ensure required CI checks pass.
- Address review feedback.
- Do not merge with failing required checks.
- Merge only after the PR is approved according to repository rules.

#### 7. After Merging

Once the PR has been merged:

```bash
git fetch --prune origin
```

Use the latest `origin/voice-enabled-features` as the starting point for the next task.

Do not base new work on an old feature branch or an outdated local integration branch.

#### Strict Rules

1. Never commit directly to `voice-enabled-features`.
2. Never push directly to `voice-enabled-features`.
3. Never create a new feature branch from another feature branch.
4. Always fetch before starting a new task.
5. Always branch from the latest `origin/voice-enabled-features`.
6. Keep independent tasks in separate branches and PRs.
7. Never discard uncommitted changes or overwrite existing work without explicit authorization.
8. Never force-push shared branches unless explicitly authorized.
9. Do not bypass required tests, CI checks or PR review requirements.
10. If branch state, existing changes or merge conflicts are unclear, inspect and resolve them before proceeding.

**The integration branch must only receive changes through reviewed Pull Requests.**