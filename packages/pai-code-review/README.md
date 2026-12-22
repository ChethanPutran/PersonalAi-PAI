# pai-code-review

An overnight, resumable, model-driven review of any codebase, taken out of PAI so other projects can use it. Standard
library only (no dependencies at all), and it imports nothing from PAI (a test enforces both).

```
discover files ─► split into chunks ─► review each chunk with the model ─► keep only findings whose quoted code is in the file
   (files.py)      (chunker.py)            (engine.py, prompts.py, parse.py)           (checks.py: quote check, dedupe)
                                                                                                   │
        report.md / report.json / issues.md  ◄─  verdict per finding (verify.py)  ◄────────────────┘
        (report.py, store.py: JSONL on disk, resumable)       direct | your own assistant | none
```

- **Any model**: plug in any `LLM` (`async complete(system, user, *, max_tokens) -> str`). `HttpLLM` talks to any
  OpenAI-compatible server (vLLM, llama.cpp, Ollama's `/v1`, a hosted gateway) with the standard library, http(s) only.
- **Resumable**: a chunk's id is its path + line range + a hash of its code; done chunks are in `chunks.jsonl`, so a re-run
  skips them and an edited chunk is reviewed again. Stop, a deadline (`max_hours`), a crash or a restart all leave a usable
  report and a resume.
- **Bounded**: files, file size, chunk size, findings per chunk (8) and per run (5000), workers (<= 8), retries with backoff,
  and a circuit breaker (`max_consecutive_failures`) that stops a run whose model is down instead of failing every chunk.
- **Safe**: paths stay inside the root (symlinks are never followed), secret files are never listed and secret values are
  masked before a model sees them, code is DATA inside boundary markers, model output is never executed. It never writes to
  the reviewed repository.
- **Honest**: a finding whose quote is not in the file is dropped and counted; a second pass reads the whole enclosing function
  and the other uses of its name and answers yes / no / unsure with a failing input. A small model's output is a list of
  leads, not proof.

## Install

```bash
# from a checkout of the PAI repository
uv add --editable ../PersonalAi-PAI/packages/pai-code-review
# or straight from git
uv add "pai-code-review @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-code-review"
# or as a tool, for the terminal command only
uv tool install ../PersonalAi-PAI/packages/pai-code-review
```

## Terminal

Model from the environment (the key is read from the environment only, never saved): `REVIEW_LLM_URL` (default
`http://localhost:8001/v1`), `REVIEW_LLM_MODEL` (default: the server's first model), `REVIEW_LLM_API_KEY` (falls back to
`LLM_PROVIDERS__LOCAL__API_KEY`, PAI's local-server key).

```bash
pai-code-review run --root /path/to/repo --paths src --out runs/mine --max-hours 8 [--workers 3] [--verify direct|none]
pai-code-review resume --out runs/mine          # continue a stopped run (Ctrl-C stops cleanly)
pai-code-review report --out runs/mine --format md|json|issues
```

Run folder: `config.json`, `state.json`, `chunks.jsonl`, `findings.jsonl`, `verdicts.jsonl`, `report.md|json`, `issues.md`.

## Python

```python
from pathlib import Path

from pai_code_review import HttpLLM, ReviewEngine, RunStore, parse_config
from pai_code_review.files import discover, resolve_root
from pai_code_review.verify import DirectVerifier, RepoView

root = resolve_root("/path/to/repo")
config = parse_config({"root": str(root), "paths": "src", "workers": 3}, default_root=str(root))
store = RunStore(Path("runs/mine"))
store.init(config)  # once; later runs reuse store.load_config()
llm = HttpLLM("http://localhost:8001/v1", "my-model", api_key="")
files, _ = discover(config, root)
engine = ReviewEngine(config, root, store, llm, DirectVerifier(llm, RepoView(root, files)), on_progress=print)
progress = await engine.run()  # engine.request_stop() from elsewhere stops it cleanly
print(store.read_report("report.md"))
```

Other verifiers: `None` (no second pass) or `AdminAIVerifier(ask)`, where `ask(question)` is an async generator of events
from your own code-reading assistant (`{"type": "answer", "text": ...}` or `{"type": "error", "message": ...}`).

## Modules

`models` (config, chunk, finding, progress), `files` (discovery, secret masking), `chunker`, `prompts`, `parse`, `checks`
(quote check, dedupe), `llm` (`LLM`, `HttpLLM`), `verify`, `store` (run folder), `report`, `engine`, `cli`.

## Tests

```bash
python -m pytest packages/pai-code-review/tests -q
```

Design: `design_docs/07_observability/code_review.md` (PAI-OBS-008) and `pai_code_review_package.md` (PAI-OBS-013) in the
PAI repository.
