"""A Python plugin's manifest `dependencies` and `postInstall` both run on the device, once, and retry after a failure."""

from __future__ import annotations

import sys

import pytest

from pai_device.plugins import PythonPluginAdapter


def _adapter(tmp_path, monkeypatch):
    a = PythonPluginAdapter()
    a._plugin_dir = tmp_path
    calls = {"pip": [], "run": []}

    async def pip(deps):
        calls["pip"].append(list(deps))

    async def run(argv, label):
        calls["run"].append((list(argv), label))

    monkeypatch.setattr(a, "_pip_install", pip)
    monkeypatch.setattr(a, "_run_streamed", run)
    return a, calls


MANIFEST = {
    "dependencies": ["playwright>=1.48,<2.0"],
    "postInstall": [["python", "-m", "playwright", "install", "chromium"]],
}


@pytest.mark.asyncio
async def test_post_install_from_the_manifest_key_runs_with_this_interpreter(tmp_path, monkeypatch):
    a, calls = _adapter(tmp_path, monkeypatch)
    await a._install_dependencies(MANIFEST)
    assert calls["pip"] == [["playwright>=1.48,<2.0"]]
    assert calls["run"] == [([sys.executable, "-m", "playwright", "install", "chromium"], "post_install")]


@pytest.mark.asyncio
async def test_old_snake_case_key_still_works(tmp_path, monkeypatch):
    a, calls = _adapter(tmp_path, monkeypatch)
    await a._install_dependencies({"post_install": [["python", "-m", "x"]]})
    assert calls["run"][0][0] == [sys.executable, "-m", "x"]


@pytest.mark.asyncio
async def test_only_the_program_is_replaced_not_arguments_named_python(tmp_path, monkeypatch):
    a, calls = _adapter(tmp_path, monkeypatch)
    await a._install_dependencies({"postInstall": [["echo", "python"]]})
    assert calls["run"][0][0] == ["echo", "python"]


@pytest.mark.asyncio
async def test_runs_once_then_is_skipped_until_the_manifest_changes(tmp_path, monkeypatch):
    a, calls = _adapter(tmp_path, monkeypatch)
    await a._install_dependencies(MANIFEST)
    await a._install_dependencies(MANIFEST)
    assert len(calls["run"]) == 1
    await a._install_dependencies({**MANIFEST, "postInstall": [["python", "-m", "other"]]})
    assert len(calls["run"]) == 2


@pytest.mark.asyncio
async def test_failed_post_install_is_retried_next_time(tmp_path, monkeypatch):
    a, _ = _adapter(tmp_path, monkeypatch)

    async def boom(argv, label):
        raise RuntimeError("download failed")

    monkeypatch.setattr(a, "_run_streamed", boom)
    with pytest.raises(RuntimeError):
        await a._install_dependencies(MANIFEST)
    assert not (tmp_path / ".deps-installed").exists()  # no stamp: the next start retries
