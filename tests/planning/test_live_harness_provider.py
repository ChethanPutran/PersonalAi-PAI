"""The live planner harness picks its provider, model, URL and reasoning level from the environment only."""

from __future__ import annotations

import importlib

import pytest

from tests.planning.live import harness


@pytest.fixture
def reload_harness(monkeypatch: pytest.MonkeyPatch):
    """Reload the harness under a given environment, and restore it afterwards."""
    for name in ("PAI_LIVE_LLM_PROVIDER", "PAI_LIVE_LLM_URL", "PAI_LIVE_LLM_MODEL", "PAI_LIVE_LLM_REASONING"):
        monkeypatch.delenv(name, raising=False)

    def _load(**env: str):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return importlib.reload(harness)

    yield _load
    monkeypatch.undo()
    importlib.reload(harness)


def test_local_is_the_default_and_sends_no_reasoning(reload_harness) -> None:
    h = reload_harness()
    assert h.LLM_PROVIDER == "local"
    assert h.LLM_URL == "http://127.0.0.1:8001/v1"
    assert h.LLM_MODEL == "Qwen/Qwen3-32B-AWQ"
    assert h.LLM_REASONING == ""  # the vLLM baselines keep thinking off


def test_airouter_uses_the_deployed_defaults(reload_harness) -> None:
    h = reload_harness(PAI_LIVE_LLM_PROVIDER="airouter")
    assert h.LLM_URL == "https://api.airouter.in/v1"
    assert h.LLM_MODEL == "alibaba/qwen3.7-flash"
    assert h.LLM_REASONING == "low"


def test_environment_overrides_win(reload_harness) -> None:
    h = reload_harness(
        PAI_LIVE_LLM_PROVIDER="airouter",
        PAI_LIVE_LLM_MODEL="anthropic/claude-haiku-5.5",
        PAI_LIVE_LLM_REASONING="none",
    )
    assert h.LLM_MODEL == "anthropic/claude-haiku-5.5"
    assert h.LLM_REASONING == "none"
