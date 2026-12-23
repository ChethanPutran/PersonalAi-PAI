"""A connected service's tools through the real app: offered, authorized, run and audited like a plugin's."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI

from pai.agent.sources import OrchestratorCapabilitySource, ToolFailed
from pai.app_context import PAIAppContext
from pai.common.enums.integrations import MCP_EXECUTOR, SERVER_TARGET, AuthKind
from pai.common.enums.permission import Origin
from pai.integrations.service import SUBJECT_UNKNOWN, IntegrationService
from pai.orchestration.capability_effects import irreversible_capabilities, unavailable_capabilities
from pai.orchestration.capability_router import CapabilityNotAvailable
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.foreach import capability_problem
from pai.planning.models import TaskSpec
from pai.planning.references import ref_denied
from pai.planning.stage_first import probe_problems
from pai.planning.taint import output_untrusted
from pai.plugins.policies import ASK_EACH_USE_REASON
from pai.security.audit.models import AuditEventType
from pai.security.authorization.decision import DecisionEffect
from pai.security.consent.models import ConsentError, GrantRequest
from pai.storage.models import UserModel
from pai.tasks.models import Task, TaskStatus
from pai.tasks.private_data import REASON
from pai_trace import sensitive
from tests.integrations.fake_service import GOOD_TOKEN, FakeService

SETTLE_SECONDS = 5.0


@dataclass
class World:
    """The running app, with the pretend service as its only connector."""

    ctx: PAIAppContext
    integrations: IntegrationService
    service: FakeService

    async def run(self, capability: str, user: str = "ana", until: TaskStatus | None = None, **parameters: Any) -> Task:
        """A planned step of a chat request, until it ends or waits for the user."""
        spec = TaskSpec(name=capability, capability=capability, parameters=parameters, retry_count=0)
        ctx = ExecutionContext(user_id=user, session_id="s1", origin=Origin.USER_DIRECT)
        await self.ctx.orchestrator.task_manager.run(spec, ctx, wait=False)
        return await self.waiting_or_done(capability, user, until)

    async def waiting_or_done(self, capability: str, user: str = "ana", until: TaskStatus | None = None) -> Task:
        """``until``: wait for this status (a task that will be tried again is "failed" for a moment first)."""
        end = asyncio.get_running_loop().time() + SETTLE_SECONDS
        while True:
            tasks = [t for t in await self.ctx.orchestrator.task_manager.list() if t.capability == capability]
            task = max((t for t in tasks if t.user_id == user), key=lambda t: t.created_at, default=None)
            settled = task and (task.terminal or (task.status == TaskStatus.PAUSED and task.confirmation))
            if task and (task.status == until if until else settled):
                return task
            assert asyncio.get_running_loop().time() < end, f"{capability} neither ended nor asked: {task}"
            await asyncio.sleep(0.02)

    async def approve(self, task: Task, scope: str) -> None:
        request = GrantRequest.model_validate({"scope": scope, "binding": {"mode": "any"}})
        security = self.ctx.orchestrator.security_manager
        await security.grant_from_confirmation(task, user_id=task.user_id, request=request)
        await self.ctx.orchestrator.task_manager.resume(task.id)

    async def agent_call(self, call_id: str, capability: str, **parameters: Any) -> dict[str, Any]:
        return await OrchestratorCapabilitySource(self.ctx.orchestrator).execute(
            user_id="ana",
            capability=capability,
            params=parameters,
            call_id=call_id,
            session_id="s1",
            agent_id="agent-1",
            device_id=None,
        )


@pytest_asyncio.fixture
async def world(app: FastAPI, service: FakeService) -> World:
    ctx = app.state.context
    await ctx.integrations.connect("ana", "demo", GOOD_TOKEN)
    return World(ctx, ctx.integrations, service)


async def offered(world: World, user: str) -> dict[str, Any]:
    entries = await world.ctx.orchestrator.capability_router.describe_capabilities_with_schema(user)
    return {cap: entry for cap, entry in entries.items() if cap.startswith("demo.")}


async def test_only_who_connected_a_service_is_offered_its_tools_until_it_is_disconnected(world: World) -> None:
    tools = await offered(world, "ana")
    assert set(tools) == {
        f"demo.{t}" for t in ("whoami", "search", "look_up", "page", "fail", "slow", "note", "send", "publish")
    }
    search = tools["demo.search"]
    assert search["parameters"]["required"] == ["query"] and "IGNORE" not in str(search)
    assert [t["executor_id"] for t in search["targets"]] == [MCP_EXECUTOR] and not search["requires_confirmation"]
    assert tools["demo.note"]["requires_confirmation"]
    assert await offered(world, "ben") == {}

    row = (await world.integrations.connections("ana"))[0]
    await world.integrations.set_tool_enabled("ana", row.id, "search", enabled=False)
    assert "demo.search" not in await offered(world, "ana")  # at once: the cached index is dropped
    await world.integrations.disconnect("ana", row.id)
    assert await offered(world, "ana") == {}


async def test_a_reading_tool_runs_from_chat_and_from_an_agent_and_is_audited(world: World) -> None:
    done = await world.run("demo.search", query="milk", limit=1)
    assert done.status == TaskStatus.COMPLETED and done.result.output == {"found": ["milk"]}
    out = await world.agent_call("c1", "demo.search", query="tea", limit=1)
    assert out["result"] == {"found": ["tea"]}
    events = world.ctx.orchestrator.security_manager.audit_logger.repository.query(limit=100)
    kinds = [e.event_type for e in events if (e.user_id, e.plugin_id, e.capability) == ("ana", "demo", "demo.search")]
    assert kinds.count(AuditEventType.EXECUTION_COMPLETED) == 2


async def test_nobody_reaches_the_connection_of_someone_else(world: World) -> None:
    before = len(world.service.seen_tokens)
    with pytest.raises(CapabilityNotAvailable):
        await world.run("demo.search", user="ben", query="milk")
    decision = await authorize(world, "ben", "demo.search")
    assert decision.effect == DecisionEffect.DENY and "not connected" in decision.reason
    assert len(world.service.seen_tokens) == before


async def authorize(world: World, user: str, capability: str, device: str = SERVER_TARGET) -> Any:
    return await world.ctx.orchestrator.security_manager.authorize(
        user_id=user, plugin_id="demo", capability=capability, device_id=device, plugin_manifest=None
    )


async def test_authorization_does_not_rely_on_what_was_offered(world: World) -> None:
    assert (await authorize(world, "ana", "demo.search")).effect == DecisionEffect.ALLOW
    assert (await authorize(world, "ana", "demo.search", device="a-phone")).effect == DecisionEffect.DENY
    assert (await authorize(world, "ana", "demo.not_in_the_file")).effect == DecisionEffect.DENY
    row = (await world.integrations.connections("ana"))[0]
    await world.integrations.set_tool_enabled("ana", row.id, "search", enabled=False)
    assert (await authorize(world, "ana", "demo.search")).effect == DecisionEffect.DENY


async def test_a_changing_tool_asks_and_the_approval_can_be_remembered(world: World) -> None:
    asked = await world.run("demo.note", text="milk")
    assert asked.status == TaskStatus.PAUSED and "Demo account" in asked.confirmation_reason
    await world.approve(asked, "always")
    done = await world.waiting_or_done("demo.note")
    assert done.status == TaskStatus.COMPLETED and done.result.output == {"saved": "milk"}
    assert (await world.run("demo.note", text="tea")).status == TaskStatus.COMPLETED


async def test_a_sending_tool_asks_every_time_also_for_an_agent(world: World) -> None:
    asked = await world.run("demo.send", to="dana", text="hi")
    assert [s.value for s in asked.confirmation.allowed_scopes] == ["once"]
    with pytest.raises(ConsentError):
        await world.approve(asked, "always")
    await world.ctx.orchestrator.task_manager.cancel(asked.id)

    call = asyncio.create_task(world.agent_call("c2", "demo.send", to="dana", text="hi"))
    try:
        while (waiting := await world.waiting_or_done("demo.send")).id == asked.id:
            await asyncio.sleep(0.02)
        assert waiting.status == TaskStatus.PAUSED and not call.done()
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


async def test_the_approval_shows_the_account_what_an_id_means_and_the_whole_text(world: World) -> None:
    text = "All of this will be read by Dana. " * 40
    asked = await world.run("demo.send", to="dana", text=text, word="Lunch")
    assert [(f.name, f.value_preview) for f in asked.confirmation.facts] == [
        ("Account", "Demo (ana-dev)"),
        ("Answers", "Lunch, [1, 2]"),
    ]
    assert text in [p.value_preview for p in asked.confirmation.parameters_summary]
    await world.ctx.orchestrator.task_manager.cancel(asked.id)

    row = (await world.integrations.connections("ana"))[0]
    await world.integrations.set_tool_enabled("ana", row.id, "look_up", enabled=False)
    facts = await world.integrations.approval_facts("ana", "demo.send", {"word": "Lunch"})
    assert facts[1] == ("Answers", SUBJECT_UNKNOWN), "it still asks, and says that it does not know"


async def test_the_admins_ask_each_use_holds_for_a_service(world: World) -> None:
    policies = world.ctx.orchestrator.task_manager.plugin_policies
    await policies.set("demo", admin_id="root", ask_each_use=True)
    asked = await world.run("demo.search", query="milk")
    assert asked.status == TaskStatus.PAUSED and asked.confirmation_reason == ASK_EACH_USE_REASON


async def test_a_schedule_may_read_but_never_send(world: World) -> None:
    async def preflight(tool: str) -> tuple[str, str]:
        found = await world.ctx.orchestrator.scheduler_service.validator.preflight(
            user_id="ana",
            capability=f"demo.{tool}",
            plugin_id="demo",
            device_id=SERVER_TARGET,
            executor_id=MCP_EXECUTOR,
            parameters={},
        )
        return found.effect, found.risk

    assert await preflight("search") == ("allow", "medium")
    assert await preflight("note") == ("approval_required", "medium")
    assert await preflight("send") == ("deny", "high")


@pytest.mark.parametrize(
    ("status", "failure_class", "then"),
    [
        (503, "external_service", TaskStatus.RETRYING),
        (429, "rate_limit", TaskStatus.RETRYING),
        (403, "permission", TaskStatus.FAILED),
    ],
)
async def test_a_failure_keeps_its_own_class(world: World, status: int, failure_class: str, then: TaskStatus) -> None:
    world.service.status = status
    failed = await world.run("demo.search", query="milk", until=then)
    assert failed.failure_class == failure_class


async def test_a_refused_token_ends_the_offer_and_is_no_glitch(world: World) -> None:
    world.service.token = "a new one"
    failed = await world.run("demo.search", query="milk")
    assert failed.failure_class == "permission" and "Connect it again" in failed.error
    assert await offered(world, "ana") == {}


async def test_an_agent_sees_a_tools_error_as_an_error(world: World) -> None:
    with pytest.raises(ToolFailed, match="no such list"):
        await world.agent_call("c3", "demo.fail", why="no such list")


async def test_planning_knows_what_the_tools_may_do(world: World) -> None:
    def step(capability: str) -> TaskSpec:
        return TaskSpec(id="t1", name=capability, capability=capability, parameters={})

    assert capability_problem("demo.search") is None and capability_problem("demo.note") is not None
    assert probe_problems([step("demo.search")]) == [] and probe_problems([step("demo.note")])
    assert ref_denied("demo.send", "to") and ref_denied("demo.send", "text") is None
    assert output_untrusted("demo.search")
    plugins = world.ctx.orchestrator.plugin_manager
    assert irreversible_capabilities(plugins) >= {"demo.send"} and "demo.note" not in irreversible_capabilities(plugins)
    router = world.ctx.orchestrator.capability_router
    assert await unavailable_capabilities(router, plugins, "ana", ["demo.search"]) == set()
    assert await unavailable_capabilities(router, plugins, "ben", ["demo.search"]) == {"demo.search"}


async def test_traces_do_not_keep_someones_own_data(world: World) -> None:
    assert world.ctx.integrations.connectors["demo"].auth is AuthKind.TOKEN
    sensitive.configure_result_capture("declared")
    assert "milk" not in str(sensitive.mask_result("demo.search", {"found": ["milk"]}))


async def test_a_web_search_asks_once_the_account_was_read(world: World) -> None:
    async with world.ctx.database.session() as session:
        session.add(UserModel(id="ana", email="ana@example.com", hashed_password="x"))
        await session.commit()
    await world.ctx.orchestrator.plugin_manager.enable("ana", "web_search")
    await world.run("demo.search", query="milk", limit=1)
    call = asyncio.create_task(world.agent_call("c3", "web.search", query="what the mail said"))
    try:
        asked = await world.waiting_or_done("web.search")
        assert asked.status == TaskStatus.PAUSED and asked.confirmation_reason == REASON
        assert not call.done()
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
