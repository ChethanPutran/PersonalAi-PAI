# Testing

How to run the tests, what each area covers, and what past CI failures taught us. CI itself is described in
[`ci-workflows.md`](ci-workflows.md).

## What exists

| Suite | Where | Runs with |
|---|---|---|
| Backend (Python) | `tests/<area>/` (about 118 files, about 1,270 tests) | `pytest tests` |
| Device agent and update library | `device/tests/` (about 26 files) | `pytest device/tests` |
| Admin UI JavaScript units | run from `tests/admin/test_js_units.py` | needs `node` |
| Flutter | `frontend/test/` | `cd frontend && flutter test` |

pytest runs with `asyncio_mode = "auto"` (see `[tool.pytest.ini_options]` in `pyproject.toml`), so `async def test_...`
works without a marker.

## Setting up

```bash
uv sync                      # or: pip install ./device && pip install -e ".[dev]" pytest-asyncio
```
Use the environment's own Python (`.venv/bin/python -m pytest ...` or `uv run pytest ...`).

Tests that start the app need these settings to exist. Throwaway values are fine:

```bash
export SECURITY__JWT_SECRET=ci-test-only-jwt-secret-not-a-real-secret-0123456789   # at least 32 characters
export SECURITY__ENCRYPTION_KEY=cGFpLWNpLXRlc3Qtb25seS1lbmNyeXB0aW9uLWtleQ==
export LLM_PROVIDERS__AIROUTER__API_KEY=ci-test-only-key
```
A `SECURITY__JWT_SECRET` shorter than 32 characters, or a placeholder, makes the app refuse to start.

## Running them

```bash
# everything CI runs for the backend (in three processes, see below)
pytest tests -q -p no:cacheprovider \
  --ignore=tests/leaks --ignore=tests/consent \
  --ignore=tests/memory/test_memory.py --ignore=tests/tasks/test_task_fail_undelivered.py
pytest tests/consent -q
pytest tests/leaks -q

# one area, or one test
pytest tests/security -q
pytest tests/integration/test_recovery_repository.py -q -k graceful

# the device agent, and just the update library
pytest device/tests -q
pytest device/tests/update tests/update -q
```

**Always runnable** (no external services, no network):
```bash
pytest tests/prompts tests/security tests/utils/test_timezone.py tests/tasks/test_task_repository.py -q
```

### Areas that must run in their own process
- **`tests/consent`**: its `conftest.py` clashes with the other `conftest.py` files when they share one run
  (`module 'conftest' has no attribute ...`). It passes on its own.
- **`tests/leaks`**: measures process-wide heap growth, so it is order-sensitive.
- **`tests/admin`**: runs the real app once for the whole session (a session-scoped `harness` fixture), so its tests
  share state. It passes as a group; if one fails, rerun it alone and compare.

### Known stale tests (ignored in CI)
- `tests/memory/test_memory.py`: calls the old store constructors.
- `tests/tasks/test_task_fail_undelivered.py`: calls APIs whose signature changed.

### Environment notes
- `tests/admin/...sigterm` can fail in some sandboxes (exit -15) and passes in CI.
- `device/tests/test_indexer.py::test_size_cap_and_unreadable` fails when run as root, because it relies on `chmod 0`.
- The JS tests are skipped, not failed, if `node` is missing.

## Writing tests

- Put a test in the folder of the area it covers. Name files `test_*.py`.
- Shared fixtures are in `tests/conftest.py`, notably `session_factory` (see the next section). Admin tests use
  `tests/admin/admin_helpers.py` (`isolated_config`, `AdminHarness`) so nothing touches your real `data/` folder.
- Every test that creates files must write under `tmp_path`: config paths such as the database, the ledger and the
  history folder are set per test in the helpers.
- Wait for the thing you observe, not a fixed `sleep`. Poll with a deadline and return as soon as it is true.
- A new CLI or script gets a test that runs it the way a user would.

## Lessons from CI failures

Each of these cost a CI round. They are written down so they are not repeated.

### 1. The in-memory test database shares one connection
`tests/conftest.py`'s `session_factory` uses in-memory SQLite on `StaticPool`: **one connection for every session**.
That is needed so the schema is visible, but it means concurrent sessions are not isolated. A polling read that closes
its session issues a `ROLLBACK` on the connection another session is in the middle of writing on, and that write is
**silently dropped**.

This made `test_graceful_shutdown_then_restart_recovers_from_database` fail only on slow runners: the manager saved
the task as `queued`, a polling read rolled it back, and the recovered run read `initialized`.

- If a test **polls** the database while another coroutine **writes**, give it a file database with a normal pool
  (see the `session_factory` fixture in `tests/integration/test_recovery_repository.py`).
- Production does not have this problem: a file database uses a normal pool.

### 2. A cache with no invalidation makes tests order-dependent
`DAGScheduler` cached the list of persisted runs for 10 seconds and did not clear it when a run was saved. A test that
listed runs, followed by one that finished a run and listed again, got the stale list. The admin `harness` is shared
by the whole session, so the order mattered. The fix was to clear the cache on write. When a test passes alone and
fails in a group, look for a shared cache or shared state.

### 3. A state change is not the same as the thing you wait for
A task became `RUNNING` **before** its invoke frame reached the fake device. A test that waited for `RUNNING` and then
simulated a shutdown could shut down before the device saw anything. Wait for the observable result (here, the device
having recorded the invoke).

### 4. A dependency bump can break the import
SQLAlchemy 2.1 no longer installs `greenlet`, so `sqlalchemy.ext.asyncio` failed to import and pytest exited with
code 4 before any test ran. The project now depends on `sqlalchemy[asyncio]`. CI tests a PR **merged with its base
branch**, so a bump that landed on the base after you branched can break your PR. Merge the base into your branch to
reproduce it.

### 5. Exit code 4 means pytest could not start
Exit code 4 is a usage or collection error, not a failing test. Read the **first** error in the log (a `conftest`
import, a missing package), not the last line.

### 6. Secrets must look real enough
The app now refuses a short or placeholder `SECURITY__JWT_SECRET`. A one-letter dummy value works for nothing that
boots the app, and can also trip tests that look for secrets in output.

## Reproducing a flaky test

A test that passes alone and fails in CI is usually a timing race. Make the machine slow and repeat it:

```bash
for i in $(seq 1 $(nproc)); do (timeout 300 python3 -c "while True: pass" &); done   # keep every core busy
fails=0
for i in $(seq 1 25); do pytest tests/path/test_file.py -q -p no:cacheprovider -k name >/dev/null 2>&1 || fails=$((fails+1)); done
echo "failed $fails of 25"
pkill -f "while True: pass"
```
To see **who** wrote what, wrap the repository method in a small pytest plugin that prints each call with a time and
a stack. That is how the dropped write in lesson 1 was found: the `queued` save was followed by a read-back of
`initialized` with no other write in between.
After a fix, repeat the loop. The recovery test went from 5 failures in 25 to 0 in 40.

## Flutter tests

```bash
cd frontend
flutter pub get
flutter analyze && flutter test
flutter test test/updates        # the update client and its shared test vectors
```
Flutter is not installed in the cloud environment where much of the backend work happened, so the Dart and Kotlin
update code has not been compiled there. Run these before building an APK.
