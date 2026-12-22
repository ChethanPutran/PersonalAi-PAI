"""The code review engine with a scripted model: no server, no network."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pai_code_review.checks import add_deduped, quote_in_file
from pai_code_review.chunker import split_file
from pai_code_review.engine import ReviewEngine
from pai_code_review.files import discover, read_text, resolve_root
from pai_code_review.models import Finding, ReviewConfig, ReviewError, parse_config
from pai_code_review.parse import extract_json, parse_findings, parse_verdict
from pai_code_review.store import RunStore, list_runs, new_run_id, valid_run_id
from pai_code_review.verify import AdminAIVerifier, DirectVerifier, RepoView

BUGGY = '''import os


def divide(a, b):
    """Divide a by b."""
    return a / b


def load(path):
    f = open(path)
    return f.read()


class Box:
    def size(self, items):
        return len(items) / len(items)
'''


def make_repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    (r / "pkg" / "calc.py").write_text(BUGGY)
    (r / "pkg" / "other.py").write_text("def ok():\n    return 1\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_calc.py").write_text(
        "from pkg.calc import divide\n\ndef test_d():\n    assert divide(4, 2) == 2\n"
    )
    (r / ".env").write_text("API_KEY=sk-abcdefghijklmnop1234\n")
    (r / "secret_config.py").write_text("password = 'hunter2hunter2'\n")
    (r / "node_modules").mkdir()
    (r / "node_modules" / "x.py").write_text("x = 1\n")
    (r / "blob.py").write_bytes(b"\0\1\2binary")
    return r


class FakeLLM:
    """Replies by looking at the prompt: a real finding for calc.py, an invented one, a verdict for checks."""

    def __init__(self, fail_first=0, always_fail=False, delay=0.0):
        self.calls, self.fail_first, self.always_fail, self.delay = [], fail_first, always_fail, delay

    async def complete(self, system, user, *, max_tokens):
        self.calls.append(user)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.always_fail or len(self.calls) <= self.fail_first:
            raise RuntimeError("model down")
        if "suspected" in user.lower() or "Suspected" in user:
            return json.dumps({"verdict": "yes", "reason": "b can be 0", "failing_input": "divide(1, 0)"})
        if "pkg/calc.py" in user:
            return json.dumps(
                {
                    "findings": [
                        {
                            "line": 6,
                            "severity": "high",
                            "category": "bug",
                            "claim": "divide by zero when b is 0",
                            "quote": "return a / b",
                            "why": "b=0 raises ZeroDivisionError",
                            "suggestion": "check b",
                        },
                        {
                            "line": 10,
                            "severity": "medium",
                            "category": "robustness",
                            "claim": "file handle is never closed",
                            "quote": "f = open(path)",
                            "why": "leaks a descriptor",
                            "suggestion": "use with",
                        },
                        {
                            "line": 6,
                            "severity": "high",
                            "category": "bug",
                            "claim": "invented problem",
                            "quote": "this line does not exist anywhere",
                        },
                    ]
                }
            )
        return json.dumps({"findings": []})


def cfg(repo: Path, **kw) -> ReviewConfig:
    base = dict(root=str(repo), workers=2, verify="direct")
    base.update(kw)
    return parse_config(base, default_root=str(repo))


async def run_engine(repo, tmp_path, llm=None, name="run1", verifier="direct", **kw):
    llm = llm or FakeLLM()
    config = cfg(repo, **kw)
    root = resolve_root(str(repo))
    store = RunStore(tmp_path / "runs" / name)
    store.init(config)
    files, _ = discover(config, root)
    ver = DirectVerifier(llm, RepoView(root, files)) if verifier == "direct" else None
    eng = ReviewEngine(config, root, store, llm, ver, retries=2, sleep=lambda s: asyncio.sleep(0))
    return eng, store, llm


# ------------------------------------------------------------------ discovery
def test_discovery_stays_inside_the_root_and_never_lists_secrets_binaries_or_vendored_code(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    (tmp_path / "outside.py").write_text("x = 1\n")
    files, truncated = discover(cfg(repo), resolve_root(str(repo)))
    assert files == ["pkg/calc.py", "pkg/other.py", "tests/test_calc.py"] and not truncated
    for bad in ("../x", "/etc", "pkg/../../x"):
        with pytest.raises(ReviewError):
            discover(cfg(repo, paths=[bad]), resolve_root(str(repo)))
    with pytest.raises(ReviewError):
        resolve_root(str(repo), allowed_roots=[str(tmp_path / "elsewhere")])
    assert discover(cfg(repo, max_files=1), resolve_root(str(repo)))[1] is True
    assert discover(cfg(repo, paths=["pkg/calc.py"]), resolve_root(str(repo)))[0] == ["pkg/calc.py"]


def test_read_text_masks_secrets_and_refuses_paths_outside(tmp_path):
    repo = make_repo(tmp_path)
    root = resolve_root(str(repo))
    assert "hunter2" not in read_text(root, "secret_config.py")
    with pytest.raises(ReviewError):
        read_text(root, "../outside.py")


# ------------------------------------------------------------------ chunker
def test_chunks_cover_every_line_once_on_function_boundaries_and_have_stable_ids():
    big = "\n".join(f"def f{i}(x):\n    return x + {i}\n" for i in range(400))
    chunks = split_file("m.py", big, 3000)
    assert len(chunks) > 3
    covered = [n for c in chunks for n in range(c.start, c.end + 1)]
    assert covered == list(range(1, len(big.splitlines()) + 1))
    assert all(c.text.splitlines()[0].startswith(("def ", "")) for c in chunks)
    assert [c.id for c in split_file("m.py", big, 3000)] == [c.id for c in chunks]
    assert split_file("m.py", big.replace("x + 1", "x + 9"), 3000)[0].id != chunks[0].id


def test_a_huge_class_is_split_per_method_and_a_syntax_error_still_chunks():
    cls = "class A:\n" + "".join(f"    def m{i}(self):\n        return {i}\n\n" for i in range(300))
    parts = split_file("a.py", cls, 2000)
    assert len(parts) > 3 and sum(c.end - c.start + 1 for c in parts) == len(cls.splitlines())
    broken = split_file("b.py", "def (:\n" * 500, 500)
    assert broken and broken[0].start == 1
    assert split_file("c.txt", "", 100) == []


# ------------------------------------------------------------------ parsing and checks
def test_parser_survives_fences_prose_truncation_and_bad_enums():
    from pai_code_review.models import Chunk

    c = Chunk("a.py", 10, 20, "x")
    reply = 'Here you go:\n```json\n{"findings":[{"line":"99","severity":"Critical","category":"vulnerability","claim":"sqli","quote":"q=1"},{"claim":"cut off'
    got = parse_findings(reply, c, 5)
    assert got == [
        {
            "path": "a.py",
            "line": 20,
            "severity": "high",
            "category": "security",
            "claim": "sqli",
            "quote": "q=1",
            "why": "",
            "suggestion": "",
        }
    ]
    assert parse_findings("no json at all", c, 5) == []
    assert extract_json('<think>x</think>{"a": 1}') == {"a": 1}
    assert parse_verdict("blah VERDICT: NO\nREASON: guarded") == {
        "verdict": "no",
        "reason": "guarded",
        "failing_input": "",
    }
    assert parse_verdict("???")["verdict"] == "unsure"


def test_quote_check_and_dedupe():
    text = "a = 1\n\n    return   a /\tb\n"
    assert (
        quote_in_file(text, "return a / b", 3)
        and not quote_in_file(text, "return a * b", 3)
        and not quote_in_file(text, "a", 1)
    )

    def mk(i, sev, claim, line=5):
        return Finding(i, "a.py", line, sev, "bug", claim, "q")

    found = []
    assert add_deduped(found, mk("1", "low", "division by zero when divisor is zero"))
    assert (
        add_deduped(found, mk("2", "high", "division by zero if divisor zero", line=7))
        and len(found) == 1
        and found[0].severity == "high"
    )
    assert not add_deduped(found, mk("3", "low", "division by zero when divisor is zero")) and len(found) == 1


# ------------------------------------------------------------------ engine
async def test_a_run_reviews_checks_and_reports_and_drops_the_invented_finding(tmp_path):
    repo = make_repo(tmp_path)
    eng, store, _llm = await run_engine(repo, tmp_path)
    p = await eng.run()
    assert p.state == "done" and p.chunks_failed == 0 and p.dropped_unquoted == 1
    found = store.findings()
    assert {f.claim for f in found} == {"divide by zero when b is 0", "file handle is never closed"}
    assert all(f.verdict == "yes" and f.failing_input == "divide(1, 0)" for f in found)
    md = store.read_report("report.md")
    assert "Confirmed by the second check" in md and "pkg/calc.py:6" in md and "invented" not in md
    assert "| bug | High |" in store.read_report("issues.md")
    assert json.loads(store.read_report("report.json"))["progress"]["state"] == "done"
    assert store.load_state()["state"] == "done"
    assert list_runs(tmp_path / "runs") == []  # only folders named like a generated run id are runs


async def test_resume_skips_reviewed_chunks_and_reviews_an_edited_one(tmp_path):
    repo = make_repo(tmp_path)
    eng, _store, llm = await run_engine(repo, tmp_path, verifier="none")
    await eng.run()
    first = len(llm.calls)
    eng2, _, llm2 = await run_engine(repo, tmp_path, verifier="none")
    p = await eng2.run()
    assert llm2.calls == [] and p.chunks_skipped == p.chunks_total and p.state == "done" and first == p.chunks_total
    (repo / "pkg" / "other.py").write_text("def ok():\n    return 2\n")
    eng3, _, llm3 = await run_engine(repo, tmp_path, verifier="none")
    await eng3.run()
    assert len(llm3.calls) == 1 and "pkg/other.py" in llm3.calls[0]


async def test_a_stop_ends_the_run_cleanly_and_resume_finishes_it(tmp_path):
    repo = make_repo(tmp_path)
    for i in range(6):
        (repo / "pkg" / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n")
    llm = FakeLLM(delay=0.02)
    eng, store, _ = await run_engine(repo, tmp_path, llm=llm, workers=1, verifier="none")
    task = asyncio.create_task(eng.run())
    while len(llm.calls) < 2:
        await asyncio.sleep(0.01)
    eng.request_stop()
    p = await task
    assert p.state == "stopped" and 0 < p.chunks_done < p.chunks_total
    assert store.read_report("report.md") is not None  # a stopped run already has a report
    eng2, _, llm2 = await run_engine(repo, tmp_path, workers=1, verifier="none")
    p2 = await eng2.run()
    assert p2.state == "done" and len(llm2.calls) == p2.chunks_total - p2.chunks_skipped


async def test_retries_recover_and_the_circuit_breaker_stops_a_dead_model(tmp_path):
    repo = make_repo(tmp_path)
    eng, store, _llm = await run_engine(repo, tmp_path, llm=FakeLLM(fail_first=1), verifier="none")
    assert (await eng.run()).state == "done" and store.done_chunks()
    for i in range(12):
        (repo / "pkg" / f"n{i}.py").write_text(f"def g{i}():\n    return {i}\n")
    config = ReviewConfig(root=str(repo), workers=1, max_consecutive_failures=3)
    store3 = RunStore(tmp_path / "runs" / "dead")
    store3.init(config)
    eng3 = ReviewEngine(
        config,
        resolve_root(str(repo)),
        store3,
        FakeLLM(always_fail=True),
        None,
        retries=1,
        sleep=lambda s: asyncio.sleep(0),
    )
    p = await eng3.run()
    assert p.state == "failed" and "3 model calls failed in a row" in p.error and p.chunks_failed == 3
    assert store3.done_chunks() == set()  # failed chunks are retried on resume


async def test_the_deadline_stops_the_run(tmp_path):
    repo = make_repo(tmp_path)
    config = ReviewConfig(root=str(repo), workers=1, max_hours=1.0)
    store = RunStore(tmp_path / "runs" / "dl")
    store.init(config)
    now = [1000.0]
    eng = ReviewEngine(
        config, resolve_root(str(repo)), store, FakeLLM(), None, clock=lambda: now[0], sleep=lambda s: asyncio.sleep(0)
    )
    orig = eng._review_one

    async def jump(meta):
        now[0] += 4000  # more than an hour passes during the first chunk
        await orig(meta)

    eng._review_one = jump
    p = await eng.run()
    assert p.state == "stopped" and p.error == "deadline reached" and p.chunks_done < p.chunks_total


def test_a_torn_last_line_and_corrupt_lines_are_ignored(tmp_path):
    store = RunStore(tmp_path / "r")
    store.add_chunk("a", findings=1, ms=1.0)
    store.add_chunk("b", findings=0, ms=1.0, failed="boom")
    with open(store.dir / "chunks.jsonl", "a") as fh:
        fh.write('{"id": "c", "findings": 2, "ms"')
    with open(store.dir / "findings.jsonl", "a") as fh:
        fh.write("not json\n[1,2]\n")
    assert store.done_chunks() == {"a"} and store.findings() == []
    assert valid_run_id(new_run_id()) and not valid_run_id("../etc")


async def test_the_admin_ai_verifier_turns_an_answer_into_a_verdict_and_errors_into_failures():
    async def ask_yes(q):
        assert "pkg/calc.py" in q
        yield {"type": "step"}
        yield {"type": "answer", "text": "Read it.\nVERDICT: YES\nREASON: b is never checked\nFAILING_INPUT: b=0"}

    async def ask_err(q):
        yield {"type": "error", "message": "out of time"}

    f = Finding("1", "pkg/calc.py", 6, "high", "bug", "x", "q")
    v = await AdminAIVerifier(ask_yes).verify(f)
    assert (v.verdict, v.failing_input) == ("yes", "b=0")
    from pai_code_review.verify import VerifyError

    with pytest.raises(VerifyError):
        await AdminAIVerifier(ask_err).verify(f)


def test_config_parsing_bounds_everything_and_the_engine_has_no_pai_runtime_imports():
    c = parse_config(
        {
            "workers": 999,
            "chunk_chars": 1,
            "max_hours": "x",
            "verify": "weird",
            "categories": "bug,evil",
            "exclude": "extra/**",
        },
        default_root="/r",
    )
    assert (
        c.workers == 8
        and c.chunk_chars == 4000
        and c.max_hours == 0.0
        and c.verify == "direct"
        and c.categories == ("bug",)
    )
    assert "extra/**" in c.exclude and "**/.env*" in c.exclude  # user excludes ADD to the safe defaults
    # Stronger than the old check (no PAI runtime module): nothing from `pai` at all, nor the device agent.
    code = (
        "import sys, pai_code_review, pai_code_review.cli; "
        "bad=[n for n in sys.modules if n.split('.')[0] in ('pai','pai_device','pai_update')]; print(bad)"
    )
    src = str(Path(__file__).resolve().parents[1] / "src")
    path = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p)
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": path}
    ).stdout
    assert out.strip() == "[]", out


# ------------------------------------------------------------------ the HTTP model adapter and the terminal wrapper
def _serve(handler):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"data": [{"id": "fake-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code, body = handler(payload, self.headers)
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def test_http_llm_sends_an_openai_request_and_turns_failures_into_llm_errors():
    from pai_code_review.llm import HttpLLM, LLMError

    seen = {}

    def ok(payload, headers):
        seen.update(payload, auth=headers.get("Authorization"))
        return 200, {"choices": [{"message": {"content": "hello"}}]}

    srv = _serve(ok)
    try:
        url = f"http://127.0.0.1:{srv.server_port}/v1"
        assert await HttpLLM(url, "m", "k").complete("sys", "usr", max_tokens=5) == "hello"
        assert seen["auth"] == "Bearer k" and seen["messages"][1]["content"] == "usr" and seen["max_tokens"] == 5
    finally:
        srv.shutdown()
    bad = _serve(lambda p, h: (500, {}))
    try:
        with pytest.raises(LLMError, match="HTTP 500"):
            await HttpLLM(f"http://127.0.0.1:{bad.server_port}/v1", "m").complete("s", "u", max_tokens=5)
    finally:
        bad.shutdown()
    with pytest.raises(LLMError, match="cannot reach"):
        await HttpLLM("http://127.0.0.1:9/v1", "m", timeout=2).complete("s", "u", max_tokens=5)


def test_the_terminal_wrapper_runs_resumes_and_prints_a_report(tmp_path, monkeypatch, capsys):
    from pai_code_review.cli import main

    def model(payload, headers):
        user = payload["messages"][1]["content"]
        if "Suspected" in user:
            return 200, {
                "choices": [{"message": {"content": '{"verdict":"yes","reason":"b can be 0","failing_input":"b=0"}'}}]
            }
        found = (
            [
                {
                    "line": 6,
                    "severity": "high",
                    "category": "bug",
                    "claim": "divide by zero",
                    "quote": "return a / b",
                    "why": "b=0",
                }
            ]
            if "pkg/calc.py" in user
            else []
        )
        return 200, {"choices": [{"message": {"content": json.dumps({"findings": found})}}]}

    srv = _serve(model)
    try:
        repo, out = make_repo(tmp_path), tmp_path / "out"
        monkeypatch.setenv("REVIEW_LLM_URL", f"http://127.0.0.1:{srv.server_port}/v1")
        assert main(["run", "--root", str(repo), "--paths", "pkg", "--out", str(out), "--workers", "1"]) == 0
        assert main(["report", "--out", str(out)]) == 0
        printed = capsys.readouterr().out
        assert "divide by zero" in printed and "Confirmed by the second check" in printed
        assert main(["resume", "--out", str(out)]) == 0  # nothing left to do, still succeeds
        assert main(["run", "--root", str(repo), "--paths", "../x", "--out", str(tmp_path / "o2")]) == 2
        assert main(["report", "--out", str(tmp_path / "none")]) == 2
    finally:
        srv.shutdown()


def test_model_server_url_must_be_http_or_https() -> None:
    from pai_code_review.llm import HttpLLM, require_http_url

    assert require_http_url("https://llm.example/v1") == "https://llm.example/v1"
    for bad in ("file:///etc/passwd", "ftp://x/y", "/just/a/path"):
        with pytest.raises(ValueError):
            require_http_url(bad)
    with pytest.raises(ValueError):
        HttpLLM("file:///etc", "m")
