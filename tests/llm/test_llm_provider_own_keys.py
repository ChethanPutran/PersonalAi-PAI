"""Every LLM provider reads its OWN key variable (ISS-0368, design PAI-LLM-011 change history).

One shared `LLM_PROVIDER__API_KEY` used to feed the airouter provider, so a vLLM key set there for the local server
reached AIRouter (HTTP 401 on every chat). These tests pin the rule: a provider reads only `api_key_env` (default
`LLM_PROVIDERS__<ID>__API_KEY`); the shared variable is read only by a provider converted from the old `llm_provider`
block and, while its own variable is unset, by the provider the old documentation tied to it (`airouter`), with a warning.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from loguru import logger

from pai.config import app as config_app
from pai.config.models.llm import LEGACY_KEY_ENV, LLMProviderEntry
from pai.llm.provider import LocalProvider

REPO = Path(__file__).resolve().parents[2]
AIROUTER_ENV = "LLM_PROVIDERS__AIROUTER__API_KEY"
LOCAL_ENV = "LLM_PROVIDERS__LOCAL__API_KEY"
OWN_VARS = (AIROUTER_ENV, LOCAL_ENV, LEGACY_KEY_ENV, "LLM_PROVIDERS__HOSTED__API_KEY", "AIROUTER_API_KEY")


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    """Loguru warnings logged while the test runs (the legacy-key warning is once per provider per process: reset it)."""
    config_app._LEGACY_KEY_WARNED.clear()
    seen: list[str] = []
    sink = logger.add(lambda m: seen.append(str(m)), level="WARNING", format="{message}")
    try:
        yield seen
    finally:
        logger.remove(sink)
        config_app._LEGACY_KEY_WARNED.clear()


def _config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], change: dict[str, Any] | None = None
) -> Any:
    """Config() over the shipped config.yaml (plus `change`) with exactly the key variables in `env` set."""
    from pai.config import settings_admin as S
    from pai.config.app import Config

    (tmp_path / "config").mkdir()
    data = S.deep_merge(yaml.safe_load((REPO / "config" / "config.yaml").read_text()), change or {})
    (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump(data))
    (tmp_path / ".env").write_text("")
    for k in ("SECURITY__JWT_SECRET", "SECURITY__ENCRYPTION_KEY"):
        monkeypatch.setenv(k, "x" * 40)
    for k in OWN_VARS:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.chdir(tmp_path)
    return Config()


def test_the_shipped_config_gives_airouter_and_local_their_own_variables(tmp_path, monkeypatch):
    cfg = _config(tmp_path, monkeypatch, {})
    assert cfg.llm_providers["airouter"].key_env("airouter") == AIROUTER_ENV
    assert cfg.llm_providers["local"].key_env("local") == LOCAL_ENV


def test_each_provider_reads_only_its_own_variable(tmp_path, monkeypatch, warnings):
    cfg = _config(tmp_path, monkeypatch, {AIROUTER_ENV: "air-key", LOCAL_ENV: "vllm-key", LEGACY_KEY_ENV: "shared-key"})
    assert cfg.llm_api_key("airouter") == "air-key"  # its own variable wins over the shared one
    assert cfg.llm_api_key("local") == "vllm-key"
    built = cfg.llm_provider_configs()
    assert (built["airouter"].api_key, built["local"].api_key) == ("air-key", "vllm-key")
    assert not cfg.llm_key_from_legacy("airouter")
    assert not any(LEGACY_KEY_ENV in w for w in warnings)  # nothing came from the shared variable


def test_the_shared_variable_never_reaches_a_provider_other_than_the_legacy_one(tmp_path, monkeypatch, warnings):
    """The bug: a vLLM key in LLM_PROVIDER__API_KEY must not reach another host, and vice versa."""
    extra = {"llm_providers": {"hosted": {"kind": "openrouter"}}}
    cfg = _config(tmp_path, monkeypatch, {LEGACY_KEY_ENV: "shared-key"}, extra)
    assert cfg.llm_api_key("local") is None
    assert cfg.llm_api_key("hosted") is None
    assert cfg.llm_provider_configs()["local"].api_key is None


def test_the_legacy_airouter_falls_back_to_the_shared_variable_with_a_warning(tmp_path, monkeypatch, warnings):
    cfg = _config(tmp_path, monkeypatch, {LEGACY_KEY_ENV: "shared-key"})
    assert cfg.llm_api_key("airouter") == "shared-key"
    assert cfg.llm_key_from_legacy("airouter")
    said = [w for w in warnings if LEGACY_KEY_ENV in w]
    assert (
        said and AIROUTER_ENV in said[0] and "shared-key" not in "".join(warnings)
    )  # names the variable, never the key
    cfg.llm_api_key("airouter")
    assert len([w for w in warnings if LEGACY_KEY_ENV in w]) == 1  # once per provider


def test_only_the_airouter_id_and_kind_without_its_own_variable_may_fall_back():
    assert LLMProviderEntry(kind="airouter").legacy_key_fallback("airouter")
    assert not LLMProviderEntry(kind="airouter").legacy_key_fallback("airouter2")
    assert not LLMProviderEntry(kind="local").legacy_key_fallback("airouter")
    assert not LLMProviderEntry(kind="airouter", api_key_env="MY_AIR_KEY").legacy_key_fallback("airouter")


def test_a_provider_from_the_old_llm_provider_block_still_reads_the_shared_variable(tmp_path, monkeypatch, warnings):
    old = {"llm_provider": {"provider": "openrouter", "model_name": "a/b"}}
    cfg = _config(tmp_path, monkeypatch, {LEGACY_KEY_ENV: "shared-key"}, old)
    assert cfg.llm_api_key("openrouter") == "shared-key"
    assert any(LEGACY_KEY_ENV in w and "LLM_PROVIDERS__OPENROUTER__API_KEY" in w for w in warnings)
    assert cfg.llm_api_key("local") is None


def test_a_local_provider_without_a_key_sends_no_authorization_header(tmp_path, monkeypatch):
    cfg = _config(tmp_path, monkeypatch, {LEGACY_KEY_ENV: "shared-key"})
    local = LocalProvider(cfg.llm_provider_configs()["local"])
    assert "Authorization" not in local._headers()
    cfg2_dir = tmp_path / "with-key"
    cfg2_dir.mkdir()
    keyed = LocalProvider(_config(cfg2_dir, monkeypatch, {LOCAL_ENV: "vllm-key"}).llm_provider_configs()["local"])
    assert keyed._headers()["Authorization"] == "Bearer vllm-key"


def test_airouter_speech_takes_the_airouter_providers_own_key(tmp_path, monkeypatch, warnings):
    cfg = _config(tmp_path, monkeypatch, {AIROUTER_ENV: "air-key", LEGACY_KEY_ENV: "vllm-key", LOCAL_ENV: "vllm-key"})
    assert cfg.voice.speech_to_text.airouter.api_key == "air-key"
    assert cfg.voice.text_to_speech.airouter.api_key == "air-key"


def test_airouter_speech_gets_no_key_from_a_non_airouter_provider(tmp_path, monkeypatch):
    extra = {"llm_providers": {"airouter": {"enabled": False}}, "llm_routes": _routes_on("local")}
    cfg = _config(tmp_path, monkeypatch, {LOCAL_ENV: "vllm-key"}, extra)
    assert cfg.voice.speech_to_text.airouter.api_key is None


def _routes_on(provider: str) -> dict[str, Any]:
    from pai.common.enums.llm import LLMRouteName

    return {str(r): {"provider": provider, "model": "m"} for r in LLMRouteName}
