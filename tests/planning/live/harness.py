"""Builds the REAL planner stack for the live tests: only the model endpoint and the user's devices are supplied.

What is real: the planning model call, the `planning.goal_decomposition` prompt (current version), `GoalDecomposer`
(parsing, normalizing, parameter checks, clarification), `PlanVerifier` (+ goal coverage), the plugin manifests in
`plugin_registry/plugins`, the built-in capabilities (a snapshot, `builtin_catalog.json`, made by
`scripts/export_planner_catalog.py`) and `CapabilityRouter`'s own index and schema code. What is stood in: the device
list (the layout below mirrors the dev stack) and the per-device "installed and enabled" state.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

# Every built-in family registers its retrieval keywords and taint allow-list when its module is imported; the server
# imports them all in app_context, so the harness must too or capability retrieval here is weaker than deployed (ISS-0341).
import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.common.enums.task import TaskType
from pai.config.model_registry import load_registry
from pai.config.models.llm import LLMProviderConfig
from pai.config.models.prompts import PromptRegistryConfig, PromptsGuardConfig
from pai.devices.models import DeviceStatus
from pai.llm.router import LLMRouter
from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry
from pai.orchestration.capability_router import CapabilityRouter, _DeviceInstall
from pai.planning.planner import Planner
from pai.plugins.manager import PluginManager
from pai.plugins.packager import PluginPackager
from pai.plugins.store import LocalArtifactStore
from pai.prompts.registry import PromptRegistry
from pai.prompts.tracker import PromptVersionTracker
from pai.security.guards.llm_guard import PromptGuard
from tests.planning.live.llm_key import live_llm_key

ROOT = Path(__file__).resolve().parents[3]
USER_ID = "live-user"
SESSION_ID = "live-session"

# Which provider plans: "local" (a vLLM / Ollama server, the default) or "airouter" (the hosted gateway the deployed
# server uses, config/config.yaml llm_providers.airouter). The provider decides what is sent with each request: local gets
# vLLM's `enable_thinking` switch, airouter gets `reasoning_effort` (only a value models.yaml lists for the model).
# Transient-failure retries (a 429 on the hosted gateway's per-key concurrency cap backs off and retries). One by
# default so a dead endpoint still fails fast; raise it when other runs share the key.
LLM_RETRIES = int(os.environ.get("PAI_LIVE_LLM_RETRIES", "1"))
LLM_PROVIDER = os.environ.get("PAI_LIVE_LLM_PROVIDER", "local").strip().lower()
AIROUTER_URL = "https://api.airouter.in/v1"  # the provider's own default (config/config.yaml comment)
LLM_URL = os.environ.get("PAI_LIVE_LLM_URL") or (
    AIROUTER_URL if LLM_PROVIDER == "airouter" else "http://127.0.0.1:8001/v1"
)
LLM_MODEL = os.environ.get("PAI_LIVE_LLM_MODEL") or (
    "alibaba/qwen3.7-flash" if LLM_PROVIDER == "airouter" else "Qwen/Qwen3-32B-AWQ"
)
LLM_KEY = live_llm_key(LLM_PROVIDER, LLM_URL)  # from the environment only; on AIRouter only the key made for tests
# The planner's reasoning level. airouter: `llm_reasoning.planner` of config/config.yaml ("low"). local: none, so the
# vLLM baselines stay comparable (thinking off, LLMProviderConfig.thinking). "" sends nothing.
LLM_REASONING = os.environ.get("PAI_LIVE_LLM_REASONING", "low" if LLM_PROVIDER == "airouter" else "").strip().lower()

# The dev stack's devices and what is installed + enabled on each (as in the failing trace e3db6e91).
LAPTOP = "31eeec7e-e46c-4454-976f-b285f94afd5f"
CATANZARO = "f18f743e-d37f-4c43-ba38-ff9bd1758500"
CLOUD = "e5fc7753f1b74fde90d3d9d273c8c858"
DEVICES = (
    # id, name, type, enabled plugin ids
    (
        LAPTOP,
        "PAI Chethan-Aspire-A514-53G",
        "desktop",
        ("camera_linux", "computer_control_linux", "desktop", "files", "shell"),
    ),
    (CATANZARO, "catanzaro", "server", ("browser_linux", "files_server")),
    (CLOUD, "My cloud server", "server", ("browser_linux",)),
)
USER_ENABLED_PLUGINS = {
    "agent",
    "browser_linux",
    "camera_linux",
    "computer_control_linux",
    "desktop",
    "files",
    "files_server",
    "shell",
}


HISTORY: dict[str, list[NS]] = {}  # session id -> earlier turns the planner is shown (set by a test)


class FakeChatRepo:
    """Serves canned conversation history by session id; the planner reads it exactly like the real repository."""

    async def recent_messages(self, session_id, *, user_id=None, limit=10):
        return list(HISTORY.get(session_id, []))[-limit:]


def turn(role: str, content: str) -> NS:
    return NS(role=role, content=content)


def llm_reachable(timeout: float = 2.0) -> bool:
    u = urllib.parse.urlparse(LLM_URL)
    try:
        with socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout=timeout):
            return True
    except OSError:
        return False


def _builtin_registry() -> BuiltinCapabilityRegistry:
    data = json.loads((Path(__file__).with_name("builtin_catalog.json")).read_text())
    reg = BuiltinCapabilityRegistry()

    async def _never(*_a, **_k):  # the planner only reads descriptions and schemas
        raise AssertionError("a live planning test must never run a capability")

    for cap_id, e in data["capabilities"].items():
        meta = data["meta"].get(cap_id, {})
        reg.register(
            BuiltinCapability(
                id=cap_id,
                description=e.get("description") or "",
                parameters=e.get("parameters") or {},
                handler=_never,
                task_type=TaskType(e.get("task_type") or "one_shot"),
                timeout_seconds=e.get("timeout_seconds"),
                plugin_id=meta.get("plugin_id", "builtin"),
                requires_user_enable=bool(e.get("requires_user_enable")),
                requires_confirmation=bool(meta.get("requires_confirmation")),
                output=e.get("output"),
            )
        )
    return reg


async def build_router(
    tmp: Path, devices: tuple = DEVICES, user_plugins: set[str] | frozenset[str] = frozenset(USER_ENABLED_PLUGINS)
) -> CapabilityRouter:
    """`devices`: (id, name, type, enabled plugin ids[, platform]) per fake device; `user_plugins`: what the user switched on."""
    pkgs = tmp / "pkgs"
    pkgs.mkdir(exist_ok=True)
    pm = PluginManager(
        event_bus=None,
        plugin_registry_dir=ROOT / "plugin_registry" / "plugins",
        artifact_store=LocalArtifactStore(pkgs),
        packager=PluginPackager(pkgs),
        session_factory=None,
    )
    await pm.registry.initialize()
    versions: dict[str, str] = {}
    for info in pm.get_catalog():
        if not getattr(info, "builtin", False) and "linux" in str(getattr(info, "platform", "linux")):
            versions[info.id] = info.version
    online = [
        NS(
            id=d[0],
            name=d[1],
            device_type=d[2],
            platform=(d[4] if len(d) > 4 else "linux"),
            status=DeviceStatus.ONLINE,
            user_id=USER_ID,
            app_version=None,
        )
        for d in devices
    ]
    dm = MagicMock()
    dm.list_devices = AsyncMock(return_value=online)
    router = CapabilityRouter(pm, dm, session_factory=None, builtin_registry=_builtin_registry())
    state = {d[0]: {p: _DeviceInstall(versions[p]) for p in d[3] if p in versions} for d in devices}
    router._user_enabled_plugin_ids = AsyncMock(return_value=set(user_plugins))
    router._device_enabled_plugin_ids = AsyncMock(return_value=state)
    return router


async def build_planner(
    tmp: Path,
    devices: tuple = DEVICES,
    user_plugins: set[str] | frozenset[str] = frozenset(USER_ENABLED_PLUGINS),
    retrieval: str = "off",
) -> Planner:
    """The real planner stack. ``retrieval``: "off" shows the model every capability (the default of these tests);
    "keywords" or "hybrid" show only what fits the goal, as the deployed server does with ``capability_retrieval``."""
    cfg = LLMProviderConfig(
        provider=LLM_PROVIDER,
        base_url=LLM_URL,
        model_name=LLM_MODEL,
        temperature=0.2,
        max_tokens=4096,
        timeout=180,
        max_retries=LLM_RETRIES,
        **({"api_key": LLM_KEY} if LLM_KEY else {}),
    )
    llm = LLMRouter(default_config=cfg)
    llm.register_route("planner", llm.default_route.provider, LLM_MODEL)
    llm.register_route("chat", llm.default_route.provider, LLM_MODEL)  # the capability selector's route
    # The deployed server's reasoning levels (app_context: llm_reasoning + models.yaml): the planner thinks a little,
    # the selector does not. A level the model does not list is not sent (the router checks models.yaml).
    llm.set_reasoning(
        {"planner": LLM_REASONING, "chat": "none"} if LLM_REASONING else {},
        load_registry(ROOT / "config" / "models.yaml").reasoning_support(),
    )
    router = await build_router(tmp, devices, user_plugins)
    planner = Planner(
        event_bus=None,
        llm_router=llm,
        capability_router=router,
        memory_manager=None,
        chat_repo=FakeChatRepo(),
        prompt_registry=PromptRegistry(PromptRegistryConfig(root=str(ROOT / "prompts"), frozen=True)),
        prompt_tracker=PromptVersionTracker(session_factory=None, enabled=False),
        prompt_guard=PromptGuard(PromptsGuardConfig()),
    )
    version = os.environ.get("PAI_LIVE_PROMPT_VERSION")  # diagnostic: plan with an older prompt, to compare
    if version:
        prompts = planner.goal_decomposer.prompts
        original = prompts.get
        prompts.get = lambda pid, version_=None, **kw: original(
            pid,
            version=version if pid == "planning.goal_decomposition" else kw.get("version", version_),
            **{k: v for k, v in kw.items() if k != "version"},
        )
    # The same switches the orchestrator sets from config/overrides.yaml (task references on, retrieval off).
    planner.goal_decomposer.task_references = True
    planner.verifier.task_references = True
    # foreach phase A (planning/foreach.py): on in the live runs, with the default caps
    planner.goal_decomposer.task_foreach = True
    planner.verifier.task_foreach = True
    # Diagnostic: constrained decoding of the whole plan (orchestrator.constrain_plan_output; local provider only).
    planner.goal_decomposer.constrain_plan_output = os.environ.get("PAI_LIVE_CONSTRAIN_PLAN", "") == "1"
    # Diagnostics: the short tool text (orchestration.compact_tool_text) and the single-tool choice, to compare.
    planner.goal_decomposer.compact_tool_text = os.environ.get("PAI_LIVE_COMPACT_TOOLS", "") == "1"
    if retrieval != "off" and os.environ.get("PAI_LIVE_TOOL_PICK", "") == "1":
        retrieval = "tools"
    if retrieval != "off":
        from pai.common.enums.planning import CapabilityRetrievalMode
        from pai.planning.capability_retrieval import CapabilityRetriever
        from pai.planning.llm_capability_select import LLMCapabilitySelector

        decomposer = planner.goal_decomposer
        decomposer.capability_retrieval = True
        if retrieval == "hybrid":
            decomposer.capability_retriever = CapabilityRetriever(
                CapabilityRetrievalMode.HYBRID, llm=LLMCapabilitySelector(llm, route="chat", timeout_seconds=15.0)
            )
        if retrieval == "tools":  # by its words alone: these runs load no embedding model
            decomposer.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.TOOLS)
    await planner.goal_decomposer.initialize()
    return planner


@dataclass
class PlanView:
    """The plan as the tests read it."""

    plan: object

    @property
    def tasks(self):
        return list(self.plan.tasks)

    @property
    def capabilities(self) -> list[str]:
        return [t.capability for t in self.tasks]

    @property
    def tool_capabilities(self) -> list[str]:
        return [t.capability for t in self.tasks if t.capability not in ("chat.reply", "chat.ask")]

    def tasks_of(self, capability: str):
        return [t for t in self.tasks if t.capability == capability]

    @property
    def asks_a_question(self) -> bool:
        return any(t.capability == "chat.ask" for t in self.tasks)

    def describe(self) -> str:
        return json.dumps(
            [
                {
                    "id": t.id,
                    "cap": t.capability,
                    "params": t.parameters,
                    "after": t.depends_on,
                    "device": t.preferred_device,
                }
                for t in self.tasks
            ],
            indent=1,
            default=str,
        )

    def references(self, task) -> set[str]:
        return self.reads_from(task)

    def reads_from(self, task) -> set[str]:
        """Ids of the tasks whose output `task` takes through a $ref parameter."""
        out: set[str] = set()
        for v in (task.parameters or {}).values():
            if isinstance(v, dict) and isinstance(v.get("$ref"), dict) and v["$ref"].get("task"):
                out.add(v["$ref"]["task"])
        return out
