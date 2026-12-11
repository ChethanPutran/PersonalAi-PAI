# pai.code_review: an overnight, resumable model review of any codebase

Design: `design_docs/07_observability/code_review.md` (PAI-OBS-008). Dev tool: the admin tab and routes exist only on a
development server with `admin.dev_tools` on (404 otherwise); the engine and the terminal command work anywhere.

```
discover files ─► split into chunks ─► review each chunk with the model ─► keep only findings whose quoted code is in the file
   (files.py)      (chunker.py)            (engine.py, prompts.py, parse.py)           (checks.py: quote check, dedupe)
                                                                                                   │
        report.md / report.json / issues.md  ◄─  verdict per finding (verify.py)  ◄────────────────┘
        (report.py, store.py: JSONL on disk, resumable)       direct | Admin AI | none
```

- **Reusable**: `models, files, chunker, parse, prompts, checks, store, report, llm, verify, engine` import nothing from the PAI runtime
  (a test enforces it). Plug in any `LLM` (`async complete(system, user, *, max_tokens) -> str`) and optional `Verifier`.
  `service.py` + `api/routes/dev_code_review.py` are the only PAI wiring.
- **Resumable**: a chunk's id is its path + line range + a hash of its code; done chunks are in `chunks.jsonl`, so a re-run skips them and
  an edited chunk is reviewed again. Stop, a deadline (`max_hours`), a crash or a server restart all leave a usable report and a Resume.
- **Bounded**: files, file size, chunk size, findings per chunk (8) and per run (5000), workers (<= 8), one run at a time, retries with backoff,
  and a circuit breaker (`max_consecutive_failures`) that stops a run whose model is down instead of failing every chunk.
- **Safe**: paths stay inside the root (symlinks are never followed), secret files are never listed and secret values are masked before a
  model sees them, code is DATA inside boundary markers, model output is never executed and is shown as text. It never writes to the repo.
- **Honest**: a finding whose quote is not in the file is dropped and counted; a second pass reads the whole enclosing function and the other
  uses of its name and answers yes / no / unsure with a failing input. A local model's output is a list of leads, not proof.

## Use it

Admin panel, Develop, **Code Review** (dev server, `admin.dev_tools: true`): fill the form, Start; watch progress; Stop / Resume; read or
download the report. Allowed roots: the repository PAI runs from, plus folders in `PAI_CODE_REVIEW_ROOTS` (path-separated).

Terminal, any OpenAI-compatible model server (`REVIEW_LLM_URL`, `REVIEW_LLM_MODEL`, `REVIEW_LLM_API_KEY`; the key is never saved):

```bash
.venv/bin/pai-code-review run --root /path/to/repo --paths src --out data/code_review/mine --max-hours 8
.venv/bin/pai-code-review resume --out data/code_review/mine
.venv/bin/pai-code-review report --out data/code_review/mine --format issues
```

Run folder (`<admin.history_dir>/code_review/<id>/`): `config.json`, `state.json`, `chunks.jsonl`, `findings.jsonl`, `verdicts.jsonl`, `report.md|json`, `issues.md`.

Tests: `.venv/bin/python -m pytest tests/code_review -q`; `node --test tests/admin/js/code_review_model.test.mjs`.
