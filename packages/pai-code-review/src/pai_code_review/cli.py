"""``pai-code-review``: the same engine from a terminal, against any OpenAI-compatible model server.

    pai-code-review run --root . --paths src --out data/code_review/mine      # start (or continue) a run
    pai-code-review resume --out data/code_review/mine                         # continue a stopped one
    pai-code-review report --out data/code_review/mine --format md             # print a report

Model: ``REVIEW_LLM_URL`` (default http://localhost:8001/v1), ``REVIEW_LLM_MODEL`` (default: the server's first model),
``REVIEW_LLM_API_KEY`` (default: ``LLM_PROVIDERS__LOCAL__API_KEY``, the local server's own key). The key is read from the environment only, never saved.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import urllib.request
from dataclasses import replace
from pathlib import Path

from .engine import ReviewEngine
from .files import discover, resolve_root
from .llm import HttpLLM, open_http, require_http_url
from .models import Progress, ReviewConfig, ReviewError, parse_config
from .store import RunStore
from .verify import DirectVerifier, RepoView


def _model_name(url: str, key: str) -> str:
    req = urllib.request.Request(
        require_http_url(url.rstrip("/") + "/models"), headers={"Authorization": f"Bearer {key}"} if key else {}
    )
    try:
        with open_http(req, 15) as resp:
            return str(json.loads(resp.read())["data"][0]["id"])
    except Exception as exc:
        raise ReviewError(f"cannot read the model list from {url}: {type(exc).__name__}; set REVIEW_LLM_MODEL") from exc


def _llm() -> HttpLLM:
    url = os.environ.get("REVIEW_LLM_URL", "http://localhost:8001/v1")
    key = os.environ.get("REVIEW_LLM_API_KEY") or os.environ.get("LLM_PROVIDERS__LOCAL__API_KEY", "")
    model = os.environ.get("REVIEW_LLM_MODEL") or _model_name(url, key)
    return HttpLLM(url, model, key)


def _print(p: Progress) -> None:
    line = f"[{p.state}] chunks {p.chunks_done}/{p.chunks_total} (failed {p.chunks_failed}) findings {p.findings}"
    if p.verify_total:
        line += f" checked {p.verified}/{p.verify_total}"
    if p.current:
        line += f"  {p.current[:60]}"
    print(line, file=sys.stderr, flush=True)


async def _run(store: RunStore, config: ReviewConfig, root: Path) -> Progress:
    llm = _llm()
    verifier = None
    if config.verify == "direct":
        files, _ = discover(config, root)
        verifier = DirectVerifier(llm, RepoView(root, files))
    engine = ReviewEngine(config, root, store, llm, verifier, on_progress=_print)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: engine.request_stop("interrupted"))
        except NotImplementedError:
            pass
    return await engine.run()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pai-code-review", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start a review (continues the run in --out if there is one)")
    r.add_argument("--root", default=".")
    r.add_argument("--paths", default="", help="comma-separated folders or files under the root")
    r.add_argument("--include", default="")
    r.add_argument("--exclude", default="")
    r.add_argument("--rules-file", default="", help="a text file with the project's rules, one per line")
    r.add_argument("--verify", default="direct", choices=["direct", "none"])
    r.add_argument("--workers", type=int, default=3)
    r.add_argument("--max-hours", type=float, default=0.0)
    r.add_argument("--out", required=True)
    s = sub.add_parser("resume", help="continue a stopped run")
    s.add_argument("--out", required=True)
    g = sub.add_parser("report", help="print a report of a run")
    g.add_argument("--out", required=True)
    g.add_argument("--format", default="md", choices=["md", "json", "issues"])
    a = ap.parse_args(argv)
    try:
        store = RunStore(Path(a.out))
        if a.cmd == "report":
            name = {"md": "report.md", "json": "report.json", "issues": "issues.md"}[a.format]
            text = store.read_report(name)
            if text is None:
                raise ReviewError("this run has no report yet")
            print(text)
            return 0
        if a.cmd == "run":
            rules = Path(a.rules_file).read_text(encoding="utf-8") if a.rules_file else ""
            config = parse_config(
                {
                    "root": a.root,
                    "paths": a.paths,
                    "include": a.include,
                    "exclude": a.exclude,
                    "rules": rules,
                    "verify": a.verify,
                    "workers": a.workers,
                    "max_hours": a.max_hours,
                },
                default_root=a.root,
            )
            root = resolve_root(config.root)
            config = replace(config, root=str(root))
            files, _ = discover(config, root)
            if not files:
                raise ReviewError("nothing to review: no file matches the folders and patterns")
            if not (Path(a.out) / "config.json").exists():
                store.init(config)
            else:
                config = store.load_config()
        else:
            config = store.load_config()
            root = resolve_root(config.root)
        p = asyncio.run(_run(store, config, root))
        print(f"{p.state}: report in {Path(a.out) / 'report.md'}", file=sys.stderr)
        return 0 if p.state in ("done", "stopped") else 1
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
