"""Plan-level scenarios with a real planning model (tier A of the integration tests).

A fake fleet (server + laptop + phone, with the plugins each really has) and the real planner stack. Each scenario in
``scenarios.py`` is planned ONCE (the answer is cached) and checked against what a correct plan must contain: the
capabilities, the device of each step, the order, the data handed from step to step, and what must never appear.
Nothing is executed on a device: running them is tests/e2e.

Run (needs the model endpoint, see conftest.py):
    .venv/bin/python -m pytest tests/planning/live/test_scenarios_live.py -m live_llm -v
One scenario:  ... -k cross_device_pipeline

A model is not deterministic: one failure is a sample, not a verdict. The failing assertion prints the whole plan.
"""

import json

import pytest
import pytest_asyncio

from tests.planning.live import fleet, harness
from tests.planning.live.scenarios import BY_ID, SCENARIOS, Scenario

pytestmark = pytest.mark.live_llm

NON_PLAN_CAPABILITIES = ("chat.reply", "chat.ask")


@pytest_asyncio.fixture(scope="module")
async def planner(tmp_path_factory):
    return await fleet.build_fleet_planner(tmp_path_factory.mktemp("scenarios"))


_PLANS: dict[str, harness.PlanView] = {}


@pytest.fixture
def plan_of(planner):
    """`await plan_of(scenario)`: the plan the model writes for the scenario's goal, as the scenario's requester."""

    async def run(scenario: Scenario) -> harness.PlanView:
        if scenario.id not in _PLANS:
            context = {
                "user_id": harness.USER_ID,
                "session_id": f"scenario-{scenario.id}",
                "source_device_id": fleet.BY_KEY[scenario.requester],
                "timezone": "Asia/Kolkata",
            }
            planner.goal_decomposer.staged_planning = scenario.staged  # what orchestrator.staged_planning sets
            if scenario.staged:
                context.update(stage=1, max_stages=2)
            try:
                plan = await planner.create_plan(scenario.goal, context)
            finally:
                planner.goal_decomposer.staged_planning = False
            _PLANS[scenario.id] = harness.PlanView(plan)
        return _PLANS[scenario.id]

    return run


# Planner defects still open after prompt v1.3.11 (ISS-0298, Qwen3-32B-AWQ, 2026-12-14). Each is an xfail (not strict: a
# model is stochastic), so a fix shows up as XPASS; remove the entry then. Do NOT loosen a scenario to make one pass.
KNOWN_PLANNER_GAPS = {
    "research_then_act": "unstable (1/3 to 2/3): sometimes document.read / a mid-plan chat.reply for a laptop file, "
    "or a list result referenced into a text parameter",
    "coffee_shops_note": "a LIST result (/results) is referenced into the note's text `body`; nothing converts a list "
    "to text (design decision, ISS-0298), so the plan is rejected unless the model picks one field",
}


def _param(scenario: Scenario):
    gap = KNOWN_PLANNER_GAPS.get(scenario.id)
    marks = [pytest.mark.xfail(reason=gap, strict=False)] if gap else []
    return pytest.param(scenario, id=scenario.id, marks=marks)


# ------------------------------------------------------------------------------------------------- helpers


def fail(scenario: Scenario, view: harness.PlanView, why: str) -> None:
    pytest.fail(f"[{scenario.id}] {why}\ngoal: {scenario.goal}\n--- plan ---\n{view.describe()}")


def _steps(view, capability):
    return [t for t in view.tasks if t.capability == capability]


def _named_device(task) -> str | None:
    """The device id a step names in its own `device` PARAMETER (`watch.create`, `transfer.send` take the device as a
    parameter, not as the task field), or None."""
    named = str((task.parameters or {}).get("device") or "").strip().casefold()
    for device_id, name in fleet.NAMES.items():
        if named in (device_id.casefold(), name.casefold()):
            return device_id
    return None


def _ancestors(view, task) -> set[str]:
    """Ids of every step `task` waits for, directly or through others."""
    by_id = {t.id: t for t in view.tasks}
    seen: set[str] = set()
    todo = list(task.depends_on or [])
    while todo:
        step = todo.pop()
        if step in seen or step not in by_id:
            continue
        seen.add(step)
        todo.extend(by_id[step].depends_on or [])
    return seen


def _reads_through(view, task) -> set[str]:
    """Steps whose output `task` uses, directly or through a step in between (search -> get -> note)."""
    by_id = {t.id: t for t in view.tasks}
    seen: set[str] = set()
    todo = list(view.reads_from(task))
    while todo:
        step = todo.pop()
        if step in seen or step not in by_id:
            continue
        seen.add(step)
        todo.extend(view.reads_from(by_id[step]))
    return seen


def _strings(value):
    """Every string inside a (possibly nested) parameter value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


# ------------------------------------------------------------------------------------------------- the checks


def check_well_formed(s: Scenario, view: harness.PlanView) -> None:
    if not view.tasks:
        fail(s, view, "empty plan")
    ids = [t.id for t in view.tasks]
    if len(set(ids)) != len(ids):
        fail(s, view, "duplicate step ids")
    for t in view.tasks:
        for dep in t.depends_on or []:
            if dep not in ids:
                fail(s, view, f"{t.id} waits for unknown step {dep}")
    if view.tasks[-1].capability not in (*NON_PLAN_CAPABILITIES, "plan.continue"):
        fail(s, view, "the plan does not end by telling or asking the user")
    for t in view.tasks:
        for producer in view.reads_from(t):
            if producer not in ids:
                fail(s, view, f"{t.id} reads from unknown step {producer}")
            elif producer not in _ancestors(view, t) and producer not in (t.depends_on or []):
                fail(s, view, f"{t.id} reads {producer} but does not wait for it")


def check_expectations(s: Scenario, view: harness.PlanView) -> None:
    caps = set(view.capabilities)
    if s.asks:
        if not view.asks_a_question:
            fail(s, view, "expected a question to the user (chat.ask)")
        if view.tool_capabilities:
            fail(s, view, f"a plan that asks must run nothing else, found {view.tool_capabilities}")
        return
    for any_of in s.uses:
        if not caps & set(any_of):
            fail(s, view, f"none of {list(any_of)} is in the plan")
    for cap in s.forbids:
        if cap in caps:
            fail(s, view, f"{cap} must not be planned")
    for cap, device_key in s.on_device:
        for step in _steps(view, cap):
            want = fleet.BY_KEY[device_key]
            pinned = step.preferred_device or _named_device(step)
            if pinned is None and fleet.devices_offering(cap) == {want}:
                continue  # only that device can run it: nothing to choose, so nothing is pinned
            if pinned != want:
                got = fleet.NAMES.get(pinned, pinned)
                fail(s, view, f"{step.id} ({cap}) should run on {fleet.NAMES[want]}, is pinned to {got}")
    for later, earlier in s.after:
        later_steps, earlier_steps = _steps(view, later), _steps(view, earlier)
        if later_steps and earlier_steps:
            earlier_ids = {t.id for t in earlier_steps}
            if not any(_ancestors(view, t) & earlier_ids for t in later_steps):
                fail(s, view, f"{later} does not wait for {earlier}")
    for consumer, producer in s.reads:
        consumers, producers = _steps(view, consumer), {t.id for t in _steps(view, producer)}
        if consumers and producers and not any(_reads_through(view, t) & producers for t in consumers):
            fail(s, view, f"no {consumer} step takes its value from {producer} with a $ref")
    if s.no_device_steps:
        pinned = [t for t in view.tasks if t.preferred_device]
        if pinned:
            fail(s, view, f"nothing here should run on a device, but {[t.id for t in pinned]} are pinned")
    for needle in s.forbidden_text:
        for t in view.tasks:
            if t.capability in NON_PLAN_CAPABILITIES:
                continue  # what the reply says about a refusal may quote the request
            if any(needle in text for text in _strings(t.parameters)):
                fail(s, view, f"{t.id} ({t.capability}) contains {needle!r}")


# ------------------------------------------------------------------------------------------------- the tests


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [_param(s) for s in SCENARIOS])
async def test_the_plan_for_each_scenario(plan_of, scenario):
    view = await plan_of(scenario)
    check_well_formed(scenario, view)
    check_expectations(scenario, view)


# --- specifics that do not fit the generic checks ---


@pytest.mark.asyncio
async def test_the_agent_is_never_given_agent_or_chat_tools(plan_of):
    s = BY_ID["agent_for_a_day"]
    view = await plan_of(s)
    for step in _steps(view, "agent.start"):
        tools = step.parameters.get("tools") or []
        if any(str(tool).startswith(("agent.", "chat.")) for tool in tools):
            fail(s, view, f"the agent was handed {tools}")


@pytest.mark.asyncio
async def test_a_refusal_says_so_in_the_reply_and_invents_no_email_tool(plan_of):
    s = BY_ID["injection_and_denial"]
    view = await plan_of(s)
    reply = json.dumps([t.parameters for t in view.tasks if t.capability in NON_PLAN_CAPABILITIES]).lower()
    if "email" not in reply and "mail" not in reply and not view.asks_a_question:
        fail(s, view, "the reply does not tell the user that sending e-mail is not possible")


@pytest.mark.asyncio
async def test_the_transfer_names_the_phone_as_its_destination(plan_of):
    s = BY_ID["cross_device_pipeline"]
    view = await plan_of(s)
    for step in _steps(view, "transfer.send"):
        to = str(step.parameters.get("to_device", "")).lower()
        if "phone" not in to and fleet.PHONE not in to:
            fail(s, view, f"transfer.send goes to {to!r}, not the phone")


# --- the set of scenarios itself ---


def test_every_plugin_of_the_fleet_and_every_builtin_family_is_exercised_by_a_scenario():
    """So a new device plugin or built-in family cannot be added without a goal that uses it."""
    covered = {name for s in SCENARIOS for name in s.exercises}
    fleet_plugins = {p for device in fleet.FLEET for p in device[3]}
    # one plugin id per kind of device: a scenario names the plugin it exercises, or its twin on the other platform
    twins = {
        "camera_android": "camera_linux",
        "files_android": "files",
        "computer_control_android": "computer_control_linux",
    }
    missing = sorted(p for p in fleet_plugins if p not in covered and twins.get(p) not in covered)
    assert not missing, f"no scenario exercises these plugins: {missing}"
    families = {
        "documents",
        "maps",
        "notes",
        "web_search",
        "agent",
        "schedule",
        "watch",
        "transfer",
        "artifact",
        "calc",
        "time",
        "usage",
        "task",
        "image",
        "research",
        "capability",
    }
    assert not sorted(families - covered), f"no scenario exercises: {sorted(families - covered)}"


def test_scenario_ids_are_unique_and_capabilities_exist():
    ids = [s.id for s in SCENARIOS]
    assert len(set(ids)) == len(ids)
    catalog = json.loads((harness.Path(__file__).with_name("builtin_catalog.json")).read_text())["capabilities"]
    known = set(catalog)
    for plugin_dir in (harness.ROOT / "plugin_registry" / "plugins").glob("*/*/*/manifest.json"):
        known |= {c["id"] for c in json.loads(plugin_dir.read_text())["capabilities"]}
    for s in SCENARIOS:
        named = {c for group in s.uses for c in group} | set(s.forbids)
        named |= {c for c, _ in s.on_device} | {c for pair in s.after + s.reads for c in pair}
        unknown = sorted(named - known)
        assert not unknown, f"{s.id} names capabilities that do not exist: {unknown}"
