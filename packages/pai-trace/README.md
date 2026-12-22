# pai-trace

Request tracing and logging setup, taken out of PAI so other projects can use it. Its only dependencies are `loguru` and
`pydantic`, and it imports nothing from PAI (a test enforces this).

- **Tracer**: traces made of nested spans, carried through `await` and `asyncio.create_task` by a context variable. Also
  "lifecycle" traces for long-lived things, and `log_llm_call` / `log_tool_call` helpers.
- **TraceStore**: keeps recent traces in memory and writes each one to `<persist_dir>/<day>/<trace_id>.jsonl`.
  Long values are stored separately as blobs, old days are deleted after `retention_days`, and live subscribers can
  follow new events.
- **Redaction**: secrets are hidden by key name (`password`, `*_token`, `api_key`...) and by text shape (`sk-...`, JWTs,
  Bearer tokens, GitHub/Slack/AWS keys, PEM blocks, `password=...`) before anything is stored.
- **Sensitive values**: per-capability masking of parameters and results, plus one process-wide switch for how much tool
  output a trace may hold (`hidden` / `declared` / `full`; `full` is refused in production).
- **Code references**: a failed span records where in YOUR source the error was raised (`file:line in function`).
- **Logging**: `configure_logging(LoggingConfig)` sets up loguru sinks (terminal, app log, debug log, HTTP access log as text
  or JSONL), rotation and retention, noise filters, the stdlib-logging bridge, and keeps `?token=` out of uvicorn access logs.

## Install

```bash
# from a checkout of the PAI repository
uv add --editable ../PersonalAi-PAI/packages/pai-trace
# or straight from git
uv add "pai-trace @ git+https://github.com/<owner>/PersonalAi-PAI#subdirectory=packages/pai-trace"
# or build a wheel
uv build packages/pai-trace
```

## Use

```python
from pai_trace import Tracer, TraceStore, get_tracer, set_tracer

store = TraceStore(persist_dir="data/traces", retention_days=7)
await store.start()                      # loads recent days, starts the background writer
set_tracer(Tracer(store=store))

async with get_tracer().start_trace("job.run", attributes={"job": "nightly"}):
    async with get_tracer().span("job.fetch", url_host="example.com") as span:
        span.set_attribute("rows", 120)

await store.stop()                       # flushes the files
```

Without a store, `Tracer()` does nothing, so library code can always call `get_tracer().span(...)`.

A decorator for a function:

```python
from pai_trace.decorators import traced

@traced("billing.charge", attrs=lambda user_id, amount: {"user_id": user_id}, result=lambda r: {"ok": r.ok})
async def charge(user_id: str, amount: int) -> Receipt: ...
```

Reading traces back: `store.get_trace(trace_id)`, `store.list_traces(...)`, `store.subscribe()` for live events, or the
JSONL files directly (one `TraceEvent` per line).

## Rules for your application

Nothing application-specific is built in. Set your own rules once at startup. All of these are idempotent.

```python
from pathlib import Path
import myapp
from pai_trace import code_refs, redact, sensitive

# Error locations: frames inside this folder are shown as "src/myapp/...".
code_refs.configure_code_roots({Path(myapp.__file__).parent: "src/myapp"})

# One more secret shape for text redaction.
redact.add_pattern(r"\bmyapp_tok_[A-Za-z0-9]+", "myapp_tok_***")

# Values that are private for one operation: capability -> (parameter names, result is private).
sensitive.set_defaults({"notes.write": ({"body"}, False), "notes.read": (set(), True)})
sensitive.configure_result_capture("declared", environment="production")
```

PAI's own rules are in `src/pai/observability/profile.py`.

## Logging

```python
from pai_trace.logging import configure_logging, shutdown_logging
from pai_trace.logging_config import LoggingConfig

configure_logging(LoggingConfig(log_dir="logs"))
...
shutdown_logging()   # last step of shutdown: closes files, restores the root stdlib logger
```

For uvicorn, `pai_trace.access_redact.install_access_log_redaction()` removes `token` / `ticket` query values from access
log lines.

## Not included (yet)

- **Trace channels**: `events.trace_channel` labels a trace by PAI's own span names (chat, voice, agent...). It returns
  `""` for names it does not know.
- **Trace viewer and causal analysis**: PAI's admin Traces page and `pai.causal` (graph builder, root-cause analyzer) read
  these JSONL files but stay in PAI for now.

## Tests

```bash
.venv/bin/python -m pytest packages/pai-trace/tests -q
```
