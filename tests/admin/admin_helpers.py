"""Admin tests run the REAL app (real lifespan, DB, managers) fully isolated in a temp dir.

NOTE: Config reads only YAML — env vars such as DATABASE__URL are ignored — so isolation is done
by overriding the Config object's paths directly. Nothing here may touch ./data.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import event as _sa_event
from sqlalchemy.engine import Engine as _Engine

from pai.config.app import Config
from pai.config.models.voice import STTProviderName, TTSProviderName


@_sa_event.listens_for(_Engine, "connect")
def _sqlite_wal_for_tests(dbapi_conn, _record) -> None:
    """TEST-ONLY. The production engine uses SQLite's default rollback journal, under which
    concurrent DAG-node writes intermittently fail with "database is locked" (reported to the
    owner of storage/database.py). WAL + busy_timeout on the temp DBs keeps these tests about
    the admin features rather than about that."""
    # Only SQLite connections (the sqlite3 module or SQLAlchemy's aiosqlite adapter, both have "sqlite" in the module name).
    # This listener is global once imported: a looser test (`hasattr(conn, "_connection")`) also matched the asyncpg
    # adapter and sent PRAGMA to PostgreSQL in the same worker process (tests/storage/test_postgres_container.py).
    if "sqlite" in type(dbapi_conn).__module__:
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
        finally:
            cur.close()


ADMIN_EMAIL, USER_EMAIL, PASSWORD = "admin@example.com", "user@example.com", "password123"


def isolated_config(tmp: Path, *, test_capabilities: bool = True, history: int = 200) -> Config:
    cfg = Config()
    cfg.database.url = f"sqlite+aiosqlite:///{tmp / 'pai.db'}"
    cfg.memory.long_term.db_url = f"sqlite+aiosqlite:///{tmp / 'long_term.db'}"
    cfg.memory.episodic.db_url = f"sqlite+aiosqlite:///{tmp / 'episodic.db'}"
    cfg.memory.procedural.path = str(tmp / "procedural.json")
    cfg.memory.vector_store.enabled = False  # no embedding model download in tests
    cfg.memory.knowledge_graph.enabled = False
    cfg.logging.log_dir = tmp / "logs"
    cfg.tracing.folder = str(tmp / "traces")
    cfg.tracing.persist_dir = str(tmp / "traces")  # the TraceStore reads persist_dir (default: the REAL data/traces)
    cfg.voice.speech_to_text.provider, cfg.voice.text_to_speech.provider = STTProviderName.FAKE, TTSProviderName.FAKE
    cfg.voice.local_models.directory = str(tmp / "voice_models")
    cfg.llm_cost.ledger_path = str(tmp / "llm_usage.jsonl")  # never write into the real ./data
    cfg.admin.history_dir = str(tmp / "admin_history")
    cfg.backups.directory = str(tmp / "backups")  # never the real ./data/backups
    cfg.backups.include_files = False  # the documents folder is relative to the working directory
    cfg.llm_cost.credits_path = str(tmp / "llm_credits.json")
    cfg.llm_cost.initial_credits_usd = None  # tests must not inherit the real balance from config.yaml
    cfg.admin.test_capabilities = test_capabilities
    cfg.admin.dag_history_size = history
    return cfg


class AdminHarness:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.app = client.app
        self.ctx = client.app.state.context
        self.admin = self._login(ADMIN_EMAIL)
        self.user = self._login(USER_EMAIL)  # registered second -> not admin

    def _login(self, email: str) -> dict:
        self.client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
        r = self.client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        body = r.json()
        return {
            "id": body["user_id"],
            "is_admin": body["is_admin"],
            "h": {"Authorization": "Bearer " + body["access_token"]},
        }

    @property
    def H(self) -> dict:
        return self.admin["h"]

    def get(self, path: str, **kw):
        return self.client.get("/api/v1/admin" + path, headers=self.H, **kw)

    def post(self, path: str, **kw):
        return self.client.post("/api/v1/admin" + path, headers=self.H, **kw)

    def run_dag(self, tasks: list[dict], label: str = "t") -> str:
        r = self.post("/run/dag", json={"tasks": tasks, "label": label})
        assert r.status_code == 202, r.text
        return r.json()["request_id"]

    def wait_dag(
        self, rid: str, *, until: Callable[[dict], bool] = lambda s: s["status"] != "running", timeout: float = 15.0
    ) -> dict:
        import time

        end = time.time() + timeout
        snap: dict = {}
        while time.time() < end:
            r = self.get(f"/dags/{rid}")
            if r.status_code == 200:
                snap = r.json()
                if until(snap):
                    return snap
            time.sleep(0.05)
        raise AssertionError(f"DAG {rid} did not reach the expected state; last={snap}")

    def wait_task_status(self, tid: str, status: str, *, timeout: float = 10.0) -> dict:
        """Wait until the TASK itself (not the DAG node) reports `status`.

        A DAG node is marked running when the scheduler dispatches it, while the task manager may still list
        its backing task as queued for a moment; assert on the task only after this returns.
        """
        import time

        end = time.time() + timeout
        body: dict = {}
        while time.time() < end:
            r = self.client.get(f"/api/v1/system/tasks/{tid}", headers=self.H)
            if r.status_code == 200:
                body = r.json()
                if body.get("status") == status:
                    return body
            time.sleep(0.05)
        raise AssertionError(f"task {tid} did not reach {status!r}; last={body}")

    def audit_events(self):
        repo = self.ctx.orchestrator.security_manager.audit_logger.repository
        return [e for e in repo.events if e.event_type.value == "admin_action"]


def sleep_node(i: str, seconds: float, deps=(), **kw) -> dict:
    return {
        "id": i,
        "capability": "admin.test.sleep",
        "parameters": {"seconds": seconds},
        "depends_on": list(deps),
        **kw,
    }


def echo_node(i: str, deps=(), msg="hi") -> dict:
    return {"id": i, "capability": "admin.test.echo", "parameters": {"message": msg}, "depends_on": list(deps)}


# ---------------------------------------------------------------- real-socket server helpers
import signal as _signal
import socket as _socket
import subprocess as _subprocess
import threading as _threading


def free_port() -> int:
    with _socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_isolated_server(data: Path) -> dict:
    """Spawn serve_isolated.py (temp DB, fake voice) and wait for READY. Returns url/proc/log."""
    port = free_port()
    log = open(data / "server.log", "w")
    proc = _subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).parent / "serve_isolated.py"),
            "--port",
            str(port),
            "--data-dir",
            str(data),
        ],
        stdout=_subprocess.PIPE,
        stderr=log,
        text=True,
    )
    ready = _threading.Event()

    def pump():
        for line in proc.stdout:
            if line.startswith("READY"):
                ready.set()

    _threading.Thread(target=pump, daemon=True).start()
    assert ready.wait(90), "server did not become ready:\n" + (data / "server.log").read_text()[-2000:]
    return {"url": f"http://127.0.0.1:{port}", "proc": proc, "log": data / "server.log"}


def stop_server(info: dict) -> None:
    proc = info["proc"]
    if proc.poll() is None:
        proc.send_signal(_signal.SIGTERM)
        try:
            proc.wait(30)
        except _subprocess.TimeoutExpired:
            proc.kill()


# ----------------------------------------------------------------------------- trace seeding
def seed_traces(store) -> list[str]:
    """Append realistic traces (orchestrator run -> planner LLM call -> tool calls, incl. a failure and an
    in-flight one) to a TraceStore so the Traces tab has data without any LLM provider. Returns trace ids."""
    import time as _t
    import uuid as _u

    from pai.observability.events import TraceEvent

    now = _t.time()
    user = "11111111-aaaa-4bbb-8ccc-222222222222"

    def trace(name, goal, offset, spans, status="completed", live=False):
        tid = _u.uuid4().hex[:16]
        root = _u.uuid4().hex[:12]
        t0 = now - offset
        ev = [TraceEvent(tid, root, None, "trace.start", name, t0, attributes={"user_id": user, "goal": goal})]
        end_ts = t0
        for sp in spans:
            sid = _u.uuid4().hex[:12]
            st = t0 + sp["at"]
            ev.append(TraceEvent(tid, sid, root, "span.start", sp["name"], st, attributes={"user_id": user}))
            for pt in sp.get("points", []):
                k = pt["kind"]
                if k == "llm":
                    base = {"provider": "openrouter", "model": "anthropic/claude-sonnet-4"}
                    ev.append(
                        TraceEvent(
                            tid,
                            sid,
                            root,
                            "llm.request",
                            pt["name"],
                            st + pt["at"],
                            attributes={**base, "prompt": pt["prompt"]},
                        )
                    )
                    ev.append(
                        TraceEvent(
                            tid,
                            sid,
                            root,
                            "llm.response",
                            pt["name"],
                            st + pt["at"] + pt["ms"] / 1000,
                            duration_ms=pt["ms"],
                            attributes={
                                **base,
                                "response": pt["response"],
                                "usage": {"prompt_tokens": 842, "completion_tokens": 131, "total_tokens": 973},
                            },
                        )
                    )
                elif k == "tool":
                    call = {
                        "capability": pt["cap"],
                        "plugin": pt.get("plugin", "builtin"),
                        "device_id": "pixel-8",
                        "parameters": pt.get("params", {}),
                    }
                    ev.append(TraceEvent(tid, sid, root, "tool.call", pt["name"], st + pt["at"], attributes=call))
                    ev.append(
                        TraceEvent(
                            tid,
                            sid,
                            root,
                            "tool.result",
                            pt["name"],
                            st + pt["at"] + pt["ms"] / 1000,
                            duration_ms=pt["ms"],
                            error=pt.get("error"),
                            attributes={**call, "parameters": {}, "result": pt.get("result", {"ok": True})},
                        )
                    )
                elif k == "error":
                    ev.append(
                        TraceEvent(tid, sid, root, "error", pt["name"], st + pt["at"], error=pt["error"], attributes={})
                    )
                elif k == "log":
                    ev.append(
                        TraceEvent(
                            tid, sid, root, "log", pt["name"], st + pt["at"], attributes={"message": pt["message"]}
                        )
                    )
            ev.append(
                TraceEvent(
                    tid, sid, root, "span.end", sp["name"], st + sp["ms"] / 1000, duration_ms=sp["ms"], attributes={}
                )
            )
            end_ts = max(end_ts, st + sp["ms"] / 1000)
        if not live:
            ev.append(
                TraceEvent(
                    tid,
                    root,
                    None,
                    "trace.end",
                    name,
                    end_ts + 0.01,
                    duration_ms=(end_ts + 0.01 - t0) * 1000,
                    attributes={"status": status},
                )
            )
        for e in ev:
            store.append(e)
        return tid

    ids = [
        trace(
            "orchestrator.run",
            "Take a photo and send it to Mom",
            540,
            [
                {"name": "orchestrator.device_snapshot", "at": 0.01, "ms": 4, "points": []},
                {
                    "name": "planner.decompose",
                    "at": 0.02,
                    "ms": 2380,
                    "points": [
                        {
                            "kind": "llm",
                            "name": "llm:openrouter:claude-sonnet-4",
                            "at": 0.05,
                            "ms": 2310,
                            "prompt": "SYSTEM: You are the planning component of a personal AI agent.\nConvert the user's goal into a small executable task graph.\n\nUSER GOAL: Take a photo and send it to Mom\nCAPABILITIES: camera.capture, message.send, notification.send",
                            "response": '{"tasks": [{"id": "t1", "capability": "camera.capture"}, {"id": "t2", "capability": "message.send", "depends_on": ["t1"]}]}',
                        }
                    ],
                },
                {
                    "name": "dag.execute",
                    "at": 2.5,
                    "ms": 3100,
                    "points": [
                        {
                            "kind": "tool",
                            "name": "tool:camera.capture",
                            "at": 0.05,
                            "ms": 1480,
                            "cap": "camera.capture",
                            "plugin": "camera",
                            "params": {"facing": "back"},
                            "result": {"ok": True, "path": "/sdcard/DCIM/IMG_204.jpg"},
                        },
                        {
                            "kind": "tool",
                            "name": "tool:message.send",
                            "at": 1.6,
                            "ms": 1320,
                            "cap": "message.send",
                            "plugin": "messaging",
                            "params": {"to": "Mom", "attachment": "IMG_204.jpg"},
                            "result": {"ok": True, "message_id": "m_9921"},
                        },
                        {"kind": "log", "name": "dag.finished", "at": 3.05, "message": "2/2 tasks completed"},
                    ],
                },
            ],
        ),
        trace(
            "orchestrator.run",
            "Open the image viewer on my laptop",
            300,
            [
                {
                    "name": "planner.decompose",
                    "at": 0.02,
                    "ms": 1710,
                    "points": [
                        {
                            "kind": "llm",
                            "name": "llm:openrouter:claude-sonnet-4",
                            "at": 0.04,
                            "ms": 1650,
                            "prompt": "USER GOAL: Open the image viewer on my laptop",
                            "response": '{"tasks": [{"id": "t1", "capability": "image.open"}]}',
                        }
                    ],
                },
                {
                    "name": "dag.execute",
                    "at": 1.8,
                    "ms": 30050,
                    "points": [
                        {
                            "kind": "tool",
                            "name": "tool:image.open",
                            "at": 0.05,
                            "ms": 30000,
                            "cap": "image.open",
                            "plugin": "viewer",
                            "params": {"path": "/home/me/pic.png"},
                            "error": "Device desk-linux did not respond in 30.0s",
                            "result": {},
                        },
                        {
                            "kind": "error",
                            "name": "dag.task_failed",
                            "at": 30.1,
                            "error": "Device desk-linux did not respond in 30.0s",
                        },
                    ],
                },
            ],
            status="failed",
        ),
        trace(
            "orchestrator.run",
            "What is on my calendar tomorrow?",
            120,
            [
                {
                    "name": "orchestrator.memory_recall",
                    "at": 0.01,
                    "ms": 38,
                    "points": [{"kind": "log", "name": "memory.recalled", "at": 0.02, "message": "3 episodic items"}],
                },
                {
                    "name": "chat.reply",
                    "at": 0.06,
                    "ms": 1840,
                    "points": [
                        {
                            "kind": "llm",
                            "name": "llm:openrouter:claude-sonnet-4",
                            "at": 0.02,
                            "ms": 1790,
                            "prompt": "USER: What is on my calendar tomorrow?",
                            "response": "You have a 10:00 stand-up and a 14:30 dentist appointment.",
                        }
                    ],
                },
            ],
        ),
        trace(
            "orchestrator.run",
            "Summarise my unread email",
            6,
            [
                {
                    "name": "planner.decompose",
                    "at": 0.02,
                    "ms": 900,
                    "points": [
                        {
                            "kind": "llm",
                            "name": "llm:openrouter:claude-sonnet-4",
                            "at": 0.03,
                            "ms": 850,
                            "prompt": "USER GOAL: Summarise my unread email",
                            "response": '{"tasks": []}',
                        }
                    ],
                }
            ],
            live=True,
        ),
    ]
    return ids


def seed_overview_traces(tracer) -> list[str]:
    """Record, through the real tracer, a request shaped like the runtime writes it (route, strategy, planner with
    memory recall and a model call, a plan with a device step that worked, a denied one, one waiting for approval and a
    timeout, a replan whose web search failed over between providers, the reply, memory writes), a "try again" that follows
    it up, and an agent run whose tool call has its own linked trace. For the
    Traces overview (screenshots, manual checks); no provider or device is needed. Returns the trace ids."""
    import uuid as _u

    plan = {
        "id": "plan_demo1",
        "goal": "List my logs, then summarise the newest",
        "tasks": [
            {"id": "t1", "capability": "files.list", "parameters": {"path": "/data/pai/logs"}, "depends_on": []},
            {"id": "t2", "capability": "shell.exec", "parameters": {"command": "rm -rf /data/pai/logs"}, "depends_on": ["t1"]},
            {"id": "t3", "capability": "notes.create", "parameters": {"title": "Logs"}, "depends_on": ["t1"]},
            {"id": "t4", "capability": "web.search", "parameters": {"query": "log rotation"}, "depends_on": []},
            {"id": "t5", "capability": "chat.reply", "parameters": {}, "depends_on": ["t1", "t2", "t3", "t4"]},
        ],
    }
    fixed = {"id": "plan_demo2", "tasks": [{"id": "t4b", "capability": "web.search", "parameters": {"query": "logrotate"}, "depends_on": []}]}
    rid = f"demo_{_u.uuid4().hex[:12]}"
    llm = {"provider": "airouter", "duration_ms": 900.0, "cost_source": "configured"}

    def model_call(*, model: str, prompt: str, route: str, response: str, **usage) -> None:
        # Providers write the request, then the response (pai.llm.provider._trace_llm): two events, one call.
        tracer.log_llm_call(provider="airouter", model=model, prompt=prompt, route=route)
        tracer.log_llm_call(model=model, prompt=prompt, route=route, response=response, **usage, **llm)
    with tracer.start_trace("orchestrator.run", trace_id=rid, attributes={"user_id": "demo", "goal": plan["goal"]}):
        with tracer.span("orchestrator.strategy") as sp:
            sp.set_attribute("strategy", "single_shot")
        with tracer.span("orchestrator.route") as route:
            with tracer.span("router.generate_request", route="chat"):
                model_call(model="haiku", prompt="CHAT or ACT? List my logs", response="ACT", prompt_tokens=190,
                                    completion_tokens=1, total_tokens=191, cost_usd=0.00002, route="chat", extra={"ttft_ms": 210, "finish_reason": "stop"})
            route.set_attribute("route", "act")
            route.set_attribute("how", "llm")
        with tracer.span("orchestrator.planner", goal=plan["goal"]) as planner:
            with tracer.span("planner.create_plan_internal") as pci:
                with tracer.span("decomposer.decompose") as dec:
                    with tracer.span("memory.recall") as rec:
                        for name, attr, n in (("short_term.get_recent", "returned", 2), ("long_term.get_relevant", "result_count", 1),
                                              ("episodic.search_text", "result_count", 0), ("vector_store.search", "result_count", 3)):
                            with tracer.span(name) as s:
                                s.set_attribute(attr, n)
                        rec.set_attribute("counts", {"short_term": 2, "episodic": 0, "semantic": 3, "long_term": 1, "procedural": 0})
                    with tracer.span("router.generate_request", route="planner"):
                        model_call(model="sonnet", prompt="You are the planning component...\n" + "CAPABILITIES ...\n" * 200,
                                            response='[{"id": "t1", "capability": "files.list"}]', prompt_tokens=3608, completion_tokens=70,
                                            total_tokens=3678, cost_usd=0.0079, route="planner", extra={"ttft_ms": 640, "finish_reason": "stop"})
                    for k, v in {"prompt.id": "planning.goal_decomposition", "prompt.version": "v1.3.12", "retrieval": "ranked", "retrieval_by": "keywords",
                                 "retrieval_shown_ids": ["files.list", "files.read", "shell.exec", "notes.create", "web.search", "chat.reply"],
                                 "retrieval_of": 93, "retrieval_hidden_families": ["maps", "docker", "git"], "task_count": 5, "llm_ms": 2084}.items():
                        dec.set_attribute(k, v)
                pci.set_attribute("plan", plan)
            planner.set_attribute("plan_id", plan["id"])
        with tracer.span("orchestrator.execute_plan", plan_id=plan["id"]):
            with tracer.span("dag.task:files.list", task_id="t1", capability="files.list") as dag:
                with tracer.span("task_runner.run:files.list", task_id="t1", capability="files.list", parameters={"path": "/data/pai/logs"}) as run:
                    run.set_attribute("plugin_id", "files_server")
                    run.set_attribute("device_id", "dev-server-01")
                    with tracer.span("task_runner.authorize") as a:
                        a.set_attribute("effect", "allow")
                    with tracer.span("executor.device.execute_task", capability="files.list", device_id="dev-server-01", plugin_id="files_server") as ex:
                        out = {"entries": ["app.log", "worker.log", "access.log"]}
                        tracer.log_tool_call(capability="files.list", plugin="files_server", device_id="dev-server-01", parameters={"path": "/data/pai/logs"})
                        tracer.log_tool_call(capability="files.list", plugin="files_server", device_id="dev-server-01", result=out, duration_ms=48)
                        ex.set_attribute("result", {"success": True, "error": None, "executor_id": "device", "device_id": "dev-server-01", "output": out})
                dag.set_attribute("result", {"success": True, "output": out})
            with tracer.span("dag.task:shell.exec", task_id="t2", capability="shell.exec") as dag:
                with tracer.span("task_runner.run:shell.exec", task_id="t2", capability="shell.exec", parameters={"command": "rm -rf /data/pai/logs"}) as run:
                    with tracer.span("task_runner.authorize") as a:
                        a.set_attribute("effect", "deny")
                        a.set_attribute("reason", "command not on the whitelist")
                    run.set_error("PermissionError: Authorization denied: command not on the whitelist")
                dag.set_error("PermissionError: Authorization denied: command not on the whitelist")
            with tracer.span("dag.task:notes.create", task_id="t3", capability="notes.create"):
                with tracer.span("task_runner.run:notes.create", task_id="t3", capability="notes.create", parameters={"title": "Logs"}):
                    with tracer.span("task.confirm", reason="Creates a note") as c:
                        c.set_attribute("outcome", "waiting")
            with tracer.span("dag.task:web.search", task_id="t4", capability="web.search") as dag:
                with tracer.span("task_runner.run:web.search", task_id="t4", capability="web.search", parameters={"query": "log rotation"}):
                    with tracer.span("executor.device.execute_task", capability="web.search", device_id="dev-phone") as ex:
                        ex.set_error("timeout")
                        ex.set_attribute("cancel_sent_on_timeout", True)
                        ex.set_attribute("result", {"success": False, "error": "Device dev-phone did not respond in 30s", "output": None})
        with tracer.span("orchestrator.replan", plan_id=plan["id"], attempt=1, failed_steps=["t4"]):
            with tracer.span("planner.create_plan_internal") as pci:
                pci.set_attribute("plan", fixed)
            with tracer.span("dag.task:web.search", task_id="r1_t4b", capability="web.search", tainted_inputs=["stage_results"]):
                with tracer.span("task_runner.run:web.search", task_id="r1_t4b", capability="web.search", parameters={"query": "logrotate"}):
                    with tracer.span("executor.builtin.execute_task", capability="web.search", parameters={"query": "logrotate"}) as ex:
                        # provider auto mode (PAI-BIP-010): the attributes pai.common.provider.ProviderChain.run writes
                        with tracer.span("provider.chain", family="web_search", operation="search", order=["brave", "tavily", "duckduckgo"]) as chain:
                            chain.set_attribute("answered_by", "duckduckgo")
                            chain.set_attribute("tried", [{"provider": "tavily", "failure": "rate_limited", "message": "The 'tavily' web_search provider is rate limited (HTTP 429)."}])
                            chain.set_attribute("skipped", [{"provider": "brave", "state": "missing_key", "detail": "set WEB_SEARCH__BRAVE_API_KEY in .env"}])
                            chain.set_attribute("total_ms", 1420)
                        ex.set_attribute("result", {"results": [{"title": "logrotate(8)", "url": "https://example.org/logrotate"}]})
        with tracer.span("orchestrator.chat_reply"):
            model_call(model="haiku", prompt="You are a warm assistant...\nRESULTS: ...", response="You have 3 logs. I could not delete them.",
                                prompt_tokens=900, completion_tokens=40, total_tokens=940, route="chat", extra={"ttft_ms": 300, "finish_reason": "stop"})
        with tracer.span("orchestrator.store_interaction"):
            with tracer.span("memory.remember_interaction") as rem:
                for name in ("short_term.add", "episodic.add", "vector_store.add_document"):
                    with tracer.span(name) as s:
                        s.set_attribute("record_id", _u.uuid4().hex[:8])
                rem.set_attribute("quarantined", False)
                rem.set_attribute("episode_id", "ep-demo")

    # the next message answers... here: "try again" of that request, linked to it (pai.observability.chain)
    from pai.observability.chain import FollowUpKind, record_follow_up

    with tracer.start_trace("orchestrator.run", trace_id=f"{rid}-again", attributes={"user_id": "demo", "goal": "try again"}):
        record_follow_up(FollowUpKind.RETRY, rid, plan_id="plan_demo1")
        with tracer.span("orchestrator.route") as route:
            route.set_attribute("route", "act")
            route.set_attribute("how", "retry")

    run_id = _u.uuid4().hex[:8]
    agent_trace = f"agent_{run_id}"
    call_id = f"{run_id}:1:{_u.uuid4().hex[:8]}"
    with tracer.start_trace("agent.run", trace_id=agent_trace, attributes={"user_id": "demo", "agent_id": run_id}):
        with tracer.span("agent.model_call", agent_id=run_id, step=1):
            model_call(model="sonnet", prompt="You are an agent. Tools: files.list ...", response='{"tool": "files.list", "args": {"path": "/tmp/pai"}}',
                                prompt_tokens=1200, completion_tokens=30, total_tokens=1230, cost_usd=0.004, route="agent")
        with tracer.span("agent.tool_call", agent_id=run_id, step=1, tool="files.list", call_id=call_id):
            with tracer.start_trace("orchestrator.execute_action", trace_id=call_id, attributes={"user_id": "demo", "capability": "files.list", "device_id": "dev-server-01"}):
                with tracer.span("action.authorize", capability="files.list"):
                    pass
                with tracer.span("action.submit_task"):
                    with tracer.span("executor.device.execute_task", capability="files.list", device_id="dev-server-01", plugin_id="files_server", parameters={"path": "/tmp/pai"}) as ex:
                        ex.set_attribute("result", {"success": True, "output": {"entries": ["notes.txt"]}})
    return [rid, agent_trace, call_id]
