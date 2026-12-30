"""The live planner harness picks its provider, model, URL and reasoning level from the environment only."""

from __future__ import annotations

import importlib

import pytest

from tests.planning.live import harness
from tests.planning.live.llm_key import (
    AIROUTER_KEY_ENV,
    AIROUTER_TEST_KEY_ENV,
    LIVE_KEY_ENV,
    LiveKeyError,
    live_llm_key,
)

AIROUTER_URL = "https://api.airouter.in/v1"
LOCAL_URL = "http://127.0.0.1:8001/v1"


@pytest.fixture
def reload_harness(monkeypatch: pytest.MonkeyPatch):
    """Reload the harness under a given environment, and restore it afterwards."""
    for name in (
        "PAI_LIVE_LLM_PROVIDER",
        "PAI_LIVE_LLM_URL",
        "PAI_LIVE_LLM_MODEL",
        "PAI_LIVE_LLM_REASONING",
        LIVE_KEY_ENV,
        AIROUTER_KEY_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(AIROUTER_TEST_KEY_ENV, "the-test-key")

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
    assert h.LLM_KEY == "the-test-key"


def test_environment_overrides_win(reload_harness) -> None:
    h = reload_harness(
        PAI_LIVE_LLM_PROVIDER="airouter",
        PAI_LIVE_LLM_MODEL="anthropic/claude-haiku-5.5",
        PAI_LIVE_LLM_REASONING="none",
    )
    assert h.LLM_MODEL == "anthropic/claude-haiku-5.5"
    assert h.LLM_REASONING == "none"


@pytest.mark.parametrize(
    "env",
    [
        {},
        {AIROUTER_KEY_ENV: "server"},  # the server's key is no fallback
        {LIVE_KEY_ENV: "server"},  # nor is a key handed over by name
        {AIROUTER_TEST_KEY_ENV: "test", LIVE_KEY_ENV: "server"},  # refused, not silently ignored
        {AIROUTER_TEST_KEY_ENV: "server", AIROUTER_KEY_ENV: "server"},  # the same key twice is no test key
    ],
)
@pytest.mark.parametrize(
    ("provider", "url"),
    [("airouter", AIROUTER_URL), ("local", AIROUTER_URL), ("", "https://API.airouter.in./v1"), ("airouter", LOCAL_URL)],
)
def test_airouter_takes_only_the_test_key(provider: str, url: str, env: dict[str, str]) -> None:
    """ISS-0510: live tests spent production's credit through its key."""
    with pytest.raises(LiveKeyError) as refused:
        live_llm_key(provider, url, env=env)
    assert AIROUTER_TEST_KEY_ENV in str(refused.value)


def test_airouter_uses_the_test_key_beside_the_servers() -> None:
    env = {AIROUTER_TEST_KEY_ENV: "test", AIROUTER_KEY_ENV: "server"}
    assert live_llm_key("airouter", AIROUTER_URL, env=env) == "test"


def test_another_endpoint_never_gets_an_airouter_key() -> None:
    keys = {AIROUTER_TEST_KEY_ENV: "test", AIROUTER_KEY_ENV: "server"}
    assert live_llm_key("local", LOCAL_URL, env=keys) is None
    assert live_llm_key("local", LOCAL_URL, env={**keys, LIVE_KEY_ENV: "vllm"}) == "vllm"
    with pytest.raises(LiveKeyError):
        live_llm_key("local", LOCAL_URL, env={**keys, LIVE_KEY_ENV: "server"})


def test_the_harness_refuses_to_start_without_the_test_key(reload_harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AIROUTER_TEST_KEY_ENV)
    with pytest.raises(LiveKeyError):
        reload_harness(PAI_LIVE_LLM_PROVIDER="airouter", **{AIROUTER_KEY_ENV: "server"})
