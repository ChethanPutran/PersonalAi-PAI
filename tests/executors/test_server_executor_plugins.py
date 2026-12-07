"""ServerExecutor runs runtime.kind=server plugins and never fakes a success."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from pai.executors.server import ServerExecutor
from pai.executors.server_plugins import ServerPluginError, ServerPluginHost

PLUGIN_SRC = '''
class P:
    def __init__(self, config): self.closed = False
    async def invoke(self, capability, parameters):
        if capability == "x.bad":
            return {"ok": False, "error": "boom", "message": "it broke"}
        return {"ok": True, "echo": parameters}
    async def shutdown(self): self.closed = True
def create_plugin(config): return P(config)
'''


def _pm(tmp_path: Path):
    art = tmp_path / "1.0.0" / "linux" / "artifact"
    art.mkdir(parents=True)
    (art / "p.py").write_text(PLUGIN_SRC)
    manifest = SimpleNamespace(
        version="1.0.0",
        platforms={"linux": SimpleNamespace(artifact="linux/p.py", entrypoint="create_plugin")},
    )
    entry = SimpleNamespace(path=tmp_path / "1.0.0")
    registry = SimpleNamespace(
        get_manifest=lambda pid, v=None: manifest if pid == "p" else None,
        _versions={"p": {"1.0.0": entry}},
    )
    return SimpleNamespace(registry=registry)


async def _executor(tmp_path):
    ex = ServerExecutor(device_manager=None, plugin_host=ServerPluginHost(_pm(tmp_path)))
    await ex.start()
    return ex


@pytest.mark.asyncio
async def test_plugin_capability_is_invoked(tmp_path):
    ex = await _executor(tmp_path)
    r = await ex.execute_task({"type": "one_shot", "capability": "x.do", "plugin": "p",
                               "user_id": "u1", "parameters": {"a": 1}})
    assert r["status"] == "success"
    assert r["output"]["echo"] == {"a": 1, "user_id": "u1"}


@pytest.mark.asyncio
async def test_plugin_reported_failure_is_a_failure(tmp_path):
    ex = await _executor(tmp_path)
    r = await ex.execute_task({"type": "one_shot", "capability": "x.bad", "plugin": "p"})
    assert r["status"] == "failed" and r["error"] == "it broke"


@pytest.mark.asyncio
async def test_unknown_plugin_fails(tmp_path):
    ex = await _executor(tmp_path)
    r = await ex.execute_task({"type": "one_shot", "capability": "x.do", "plugin": "nope"})
    assert r["status"] == "failed" and "not in the registry" in r["error"]


@pytest.mark.asyncio
async def test_no_handler_is_a_failure_not_a_success(tmp_path):
    ex = await _executor(tmp_path)
    r = await ex.execute_task({"type": "one_shot", "capability": "mystery.thing"})
    assert r["status"] == "failed"
    assert "no_handler_for_capability" in r["error"]


@pytest.mark.asyncio
async def test_shutdown_closes_plugins(tmp_path):
    host = ServerPluginHost(_pm(tmp_path))
    inst = await host._instance("p", None)
    await host.shutdown()
    assert inst.closed
