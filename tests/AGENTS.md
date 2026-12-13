# tests/ — backend test suite

Adds to the root `AGENTS.md` (section 6, Testing).

- One folder per area (`tests/<area>/`); no test files at the top level. A new module gets `test_<module>.py` in its area.
- Fixtures come from `conftest.py` files (in-memory SQLite `session_factory`, ...). **Never `import conftest`**: with several
  directories in one process it returns another directory's module; expose what you need through a fixture.
- Build inputs with the real Pydantic models, not hand-written dicts, so a contract change fails the test.
- No network, real LLM, Docker or clock sleeps in the default run. Use a fake, or mark `integration` / `live_llm`
  (deselected by default). Wait on events (`await bus._event_queue.join()`), never on `sleep`.
- `tests/leaks` measures memory and must not depend on what ran before it: run it alone; do not add logging noise or
  retained state to it.
- Lint for tests is lighter (no annotation, docstring, print or magic-number rules) but new test files are still formatted
  with `ruff format` and must be clean under the ratchet.
- Never delete, skip or weaken a test to get a change in. Say why in the PR if a test was wrong.
- Run only what you need: `.venv/bin/python -m pytest tests/<area> -q`; the whole suite with
  `.venv/bin/python scripts/run_tests_parallel.py`.
