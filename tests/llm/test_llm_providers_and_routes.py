"""Several LLM providers, every model call on a named route (design PAI-LLM-011).

Config: providers by id, every catalogue route with a provider + model, validation, the old single-provider shape, keys
read from the .env variable a provider names. Router: providers by id, kind-specific request fields, reload all or
nothing. Code: no model call names its route with a string literal; planner calls pick their route from the context.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from pai.common.enums.llm import LLMRouteName
from pai.config.models.llm import (
    LEGACY_KEY_ENV,
    LLMProviderEntry,
    RouteTarget,
    check_llm_wiring,
    convert_legacy_llm,
    default_key_env,
)
from pai.llm.models import LLMMessage, LLMRequest, LLMResponse
from pai.llm.router import LLMProviderBuildError, LLMRouter
from pai.llm.routes import ROUTE_SPECS, ROUTES_NEEDING_TOOLS
from pai.planning.goal_decomposer import planner_route
from pai.planning.staging import EXPAND_CONTEXT_KEY

REPO = Path(__file__).resolve().parents[2]
ROUTES = [str(r) for r in LLMRouteName]


def _all_routes(provider: str, model: str = "m/x") -> dict[str, dict[str, str]]:
    return {r: {"provider": provider, "model": model} for r in ROUTES}


# ── the catalogue ───────────────────────────────────────────────────────────


def test_every_route_has_a_spec_with_a_description_and_tool_routes_are_the_planning_and_agent_ones():
    assert set(ROUTE_SPECS) == set(LLMRouteName)
    assert all(len(s.description) > 20 and s.label for s in ROUTE_SPECS.values())
    assert {"planner", "planner_outline", "planner_expand", "agent"} <= ROUTES_NEEDING_TOOLS
    assert "chat" not in ROUTES_NEEDING_TOOLS
    assert all("." not in r for r in ROUTES)  # Settings addresses llm_routes.<name> by dotted path


@pytest.mark.parametrize("file", ["config/config.yaml", "config/config-dev.yaml"])
def test_the_shipped_files_configure_every_route_on_a_configured_provider(file):
    base = yaml.safe_load((REPO / "config" / "config.yaml").read_text())
    data = yaml.safe_load((REPO / file).read_text())
    providers = {pid: LLMProviderEntry(**p) for pid, p in base["llm_providers"].items()}
    routes = {name: RouteTarget(**t) for name, t in data["llm_routes"].items()}
    assert check_llm_wiring(providers, routes, ROUTES) == []


def _route_literals(tree: ast.AST) -> list[tuple[int, str]]:
    """`route="..."` keyword arguments and `route: str = "..."` defaults written as plain strings."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in ("route", "model_route"):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                found.append((node.value.lineno, node.value.value))
        if isinstance(node, ast.arguments):
            args = [*node.posonlyargs, *node.args, *node.kwonlyargs]
            defaults = [*([None] * (len(node.posonlyargs) + len(node.args) - len(node.defaults))), *node.defaults]
            defaults += node.kw_defaults
            for arg, default in zip(args, defaults, strict=False):
                if arg.arg == "route" and isinstance(default, ast.Constant) and isinstance(default.value, str):
                    found.append((default.lineno, default.value))
    return found


def test_no_model_call_in_the_server_names_its_route_with_a_string_literal():
    """Every route is an LLMRouteName member (R4): a literal would bypass the catalogue and its configuration."""
    offenders = []
    for path in sorted((REPO / "src" / "pai").rglob("*.py")):
        for line, value in _route_literals(ast.parse(path.read_text(), str(path))):
            offenders.append(f"{path.relative_to(REPO)}:{line} route={value!r}")
    assert offenders == []


@pytest.mark.parametrize(
    ("context", "correcting", "route"),
    [
        ({}, False, LLMRouteName.PLANNER),
        ({"plan_feedback": ["x"]}, False, LLMRouteName.PLANNER_CORRECTION),
        ({}, True, LLMRouteName.PLANNER_CORRECTION),
        ({"stage_results": "s1"}, False, LLMRouteName.PLANNER_NEXT_STAGE),
        ({"stage_results": "s1", "recovery": True}, False, LLMRouteName.PLANNER_RECOVERY),
        ({EXPAND_CONTEXT_KEY: "step", "stage_results": "outline"}, False, LLMRouteName.PLANNER_EXPAND),
    ],
)
def test_the_planner_route_follows_the_kind_of_planning(context, correcting, route):
    assert planner_route(context, correcting=correcting) is route


# ── config ──────────────────────────────────────────────────────────────────


def test_wiring_problems_name_the_setting():
    providers = {"local": LLMProviderEntry(kind="local"), "off": LLMProviderEntry(kind="openai", enabled=False)}
    routes = {r: RouteTarget(provider="local", model="m") for r in ROUTES if r != "agent"}
    routes["chat"] = RouteTarget(provider="nowhere", model="m")
    routes["planner"] = RouteTarget(provider="off", model="m")
    routes["made_up"] = RouteTarget(provider="local", model="m")
    problems = check_llm_wiring(providers, routes, ROUTES)
    text = "\n".join(problems)
    assert "missing agent" in text
    assert "llm_routes.chat: provider 'nowhere' is not in llm_providers" in text
    assert "llm_routes.planner: provider 'off' is disabled" in text
    assert "llm_routes.made_up: no such route" in text


def test_a_provider_is_a_connection_and_unknown_fields_or_bad_names_are_refused():
    entry = LLMProviderEntry(kind="local", base_url="http://gpu:8000/v1", models=["Qwen/X"])
    assert entry.key_env("gpu_box") == default_key_env("gpu_box") == "LLM_PROVIDERS__GPU_BOX__API_KEY"
    runtime = entry.to_provider_config("k", "Qwen/X")
    assert (runtime.provider, runtime.base_url, runtime.api_key, str(runtime.model_name)) == (
        "local",
        "http://gpu:8000/v1",
        "k",
        "Qwen/X",
    )
    with pytest.raises(ValidationError):
        LLMProviderEntry(kind="local", model="x")  # a provider has no model: routes choose it
    with pytest.raises(ValidationError):
        LLMProviderEntry(kind="local", api_key_env="NOT A NAME")
    with pytest.raises(ValidationError):
        RouteTarget(provider="Bad Id", model="m")


def test_the_old_single_provider_shape_becomes_a_provider_and_the_default_route():
    data = convert_legacy_llm(
        {
            "llm_provider": {"provider": "local", "base_url": "http://x/v1", "model": "Qwen/X", "thinking": True},
            "llm_routes": {"planner": "Qwen/P"},
        }
    )
    assert "llm_provider" not in data
    assert data["llm_providers"]["local"] == {
        "base_url": "http://x/v1",
        "thinking": True,
        "api_key_env": LEGACY_KEY_ENV,
        "kind": "local",
    }
    assert data["llm_routes"] == {
        "planner": {"provider": "local", "model": "Qwen/P"},
        "default": {"provider": "local", "model": "Qwen/X"},
    }


def test_a_plain_model_route_without_a_provider_to_put_it_on_is_an_error():
    with pytest.raises(ValueError, match=r"llm_routes\.chat"):
        convert_legacy_llm(
            {
                "llm_providers": {"a": {"kind": "local"}, "b": {"kind": "airouter"}},
                "llm_routes": {"chat": "x/y"},
            }
        )
    one = convert_legacy_llm({"llm_providers": {"a": {"kind": "local"}}, "llm_routes": {"chat": "x/y"}})
    assert one["llm_routes"]["chat"] == {"provider": "a", "model": "x/y"}  # the only provider


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any] | None = None) -> Any:
    """Config() over the shipped config.yaml with `change` deep-merged into it (one file: overrides.yaml is ignored in tests)."""
    from pai.config import settings_admin as S
    from pai.config.app import Config

    (tmp_path / "config").mkdir()
    data = S.deep_merge(yaml.safe_load((REPO / "config" / "config.yaml").read_text()), change or {})
    (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump(data))
    for k in ("SECURITY__JWT_SECRET", "SECURITY__ENCRYPTION_KEY"):
        monkeypatch.setenv(k, "x" * 40)
    monkeypatch.chdir(tmp_path)
    return Config()


def test_a_providers_key_is_read_from_the_variable_it_names_in_the_environment_or_dotenv(tmp_path, monkeypatch):
    extra = {
        "llm_providers": {
            "hosted_b": {"kind": "openrouter", "api_key_env": "MY_OPENROUTER_KEY"},
            "hosted_c": {"kind": "openrouter"},
        }
    }
    (tmp_path / ".env").write_text("LLM_PROVIDERS__HOSTED_C__API_KEY=from-dotenv\n")
    monkeypatch.setenv("MY_OPENROUTER_KEY", "from-env")
    monkeypatch.delenv("LLM_PROVIDERS__HOSTED_C__API_KEY", raising=False)
    cfg = _config(tmp_path, monkeypatch, extra)
    assert cfg.llm_api_key("hosted_b") == "from-env"
    assert cfg.llm_api_key("hosted_c") == "from-dotenv"
    assert cfg.llm_api_key("local") is None
    built = cfg.llm_provider_configs()
    assert built["hosted_b"].api_key == "from-env" and built["local"].api_key is None
    assert "from-env" not in repr(cfg.llm_providers) and "from-env" not in str(cfg.model_dump())  # never in the config


def test_a_config_whose_route_names_an_unknown_provider_does_not_load(tmp_path, monkeypatch):
    with pytest.raises(ValidationError, match="not in llm_providers"):
        _config(tmp_path, monkeypatch, {"llm_routes": {"chat": {"provider": "nowhere", "model": "m"}}})


def test_reasoning_for_a_route_outside_the_catalogue_is_refused(tmp_path, monkeypatch):
    with pytest.raises(ValidationError, match=r"llm_reasoning\.made_up"):
        _config(tmp_path, monkeypatch, {"llm_reasoning": {"made_up": "low"}})


# ── router ──────────────────────────────────────────────────────────────────


class FakeProvider:
    """Stands in for a built provider: records requests."""

    def __init__(self, config: Any) -> None:
        self.config, self.calls = config, []
        self.price_book = self.cost_tracker = None

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        return LLMResponse(content="ok", provider=str(self.config.provider), model=str(request.model))

    async def aclose(self) -> None:
        return None


@pytest.fixture
def fake_providers(monkeypatch):
    import pai.llm.router as router_mod
    from pai.llm.provider import LLMConfigurationError

    def create(config):
        if str(config.provider) != "local" and not config.api_key:
            raise LLMConfigurationError("no API key")
        return FakeProvider(config)

    monkeypatch.setattr(router_mod, "create_provider", create)


def _router(providers: dict[str, Any], routes: dict[str, tuple[str, str]]) -> LLMRouter:
    return LLMRouter(
        providers={pid: e.to_provider_config(key, None) for pid, (e, key) in providers.items()},
        routes=routes,
        key_envs={pid: e.key_env(pid) for pid, (e, _k) in providers.items()},
    )


async def test_two_providers_side_by_side_each_route_on_its_own(fake_providers):
    r = _router(
        {
            "airouter": (LLMProviderEntry(kind="airouter"), "k"),
            "gpu": (LLMProviderEntry(kind="local", base_url="http://gpu/v1"), None),
        },
        {"default": ("airouter", "a/b"), "planner": ("gpu", "Qwen/X"), "chat": ("airouter", "c/d")},
    )
    msgs = [LLMMessage(role="user", content="hi")]
    await r.generate_request(LLMRequest(messages=msgs), route=LLMRouteName.PLANNER)
    await r.generate_request(LLMRequest(messages=msgs), route=LLMRouteName.CHAT)
    await r.generate_request(LLMRequest(messages=msgs))  # no route = the default route
    gpu, air = r.get_provider("gpu"), r.get_provider("airouter")
    assert [str(c.model) for c in gpu.calls] == ["Qwen/X"]
    assert [str(c.model) for c in air.calls] == ["c/d", "a/b"]
    assert r.kind_of("gpu") == "local" and r.route_table()["planner"] == ("gpu", "Qwen/X")


async def test_kind_specific_fields_follow_the_kind_behind_the_id(fake_providers):
    r = _router(
        {"air": (LLMProviderEntry(kind="airouter"), "k"), "box": (LLMProviderEntry(kind="local"), None)},
        {"default": ("air", "a/b"), "planner": ("box", "Qwen/X"), "chat": ("air", "a/b")},
    )
    r.set_reasoning({"planner": "low", "chat": "low"}, {"a/b": ("low",)})
    msgs = [LLMMessage(role="user", content="hi")]
    await r.generate_request(LLMRequest(messages=msgs, json_schema={"type": "object"}), route=LLMRouteName.PLANNER)
    await r.generate_request(LLMRequest(messages=msgs, json_schema={"type": "object"}), route=LLMRouteName.CHAT)
    local_req, air_req = r.get_provider("box").calls[0], r.get_provider("air").calls[0]
    assert local_req.extra["chat_template_kwargs"] == {"enable_thinking": True} and "response_format" in local_req.extra
    assert air_req.extra.get("reasoning_effort") == "low" and "response_format" not in air_req.extra


def test_a_used_provider_without_its_key_names_the_variable_and_an_unused_one_is_skipped(fake_providers):
    with pytest.raises(LLMProviderBuildError, match="LLM_PROVIDERS__HOSTED__API_KEY"):
        _router(
            {"hosted": (LLMProviderEntry(kind="openrouter"), None), "box": (LLMProviderEntry(kind="local"), None)},
            {"default": ("hosted", "a/b")},
        )
    r = _router(
        {"hosted": (LLMProviderEntry(kind="openrouter"), None), "box": (LLMProviderEntry(kind="local"), None)},
        {"default": ("box", "Qwen/X")},
    )
    with pytest.raises(ValueError, match="not registered"):
        r.get_provider("hosted")


def test_a_failed_reload_leaves_the_running_router_as_it_was(fake_providers):
    r = _router({"box": (LLMProviderEntry(kind="local"), None)}, {"default": ("box", "Qwen/X")})
    before = (r.route_table(), dict(r._providers))
    hosted = LLMProviderEntry(kind="openrouter")
    with pytest.raises(LLMProviderBuildError):
        r.reconfigure_from(
            {"hosted": hosted.to_provider_config(None, None)},
            {"default": ("hosted", "a/b")},
            key_envs={"hosted": hosted.key_env("hosted")},
        )
    assert (r.route_table(), dict(r._providers)) == before
    r.reconfigure_from(
        {"box": LLMProviderEntry(kind="local").to_provider_config(None, None)}, {"default": ("box", "Qwen/Y")}
    )
    assert r.resolve_route(None).model == "Qwen/Y"
