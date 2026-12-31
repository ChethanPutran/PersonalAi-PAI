"""Offline guard for the graded live tiers (tests/planning/live/tiers): no model, no network, fast.

The tiers are data checked against a real model on demand, so they can rot silently: a renamed capability, a plugin
that moved, an expectation that cannot be met. These tests fail the moment a scenario names something that does not
exist, asks for something the scenario's fleet cannot offer, or a checker rule stops working. They also run the
whole runner (plan, fake execution, decision code, follow-up plan) against a scripted planner.
"""

import asyncio
import json
from types import SimpleNamespace

import jsonschema
import pytest

from pai.planning.goal_decomposer import MANIFEST_ASKS_KEY
from pai.planning.models import TaskSpec
from tests.planning.live import fleet, harness
from tests.planning.live.tiers import catalog, pool, runner, sim
from tests.planning.live.tiers.registry import ALL, BY_ID, BY_TIER
from tests.planning.live.tiers.spec import (
    PASS_RATE,
    Code,
    Expect,
    Failing,
    Flags,
    Scenario,
    Sim,
    SimKind,
    Tier,
    check,
)

KNOWN = catalog.capabilities()
BUILTIN_PREFIXES = {c.split(".")[0] for c, i in KNOWN.items() if i.builtin}


def named_capabilities(expect: Expect) -> set[str]:
    out = {c for group in expect.uses for c in group} | set(expect.forbids)
    out |= {c for c, _ in expect.on_device} | {
        c for pair in (*expect.after, *expect.reads, *expect.parallel) for c in pair
    }
    out |= {c for c, _, p in expect.reads_param} | {p for _, _, p in expect.reads_param}
    out |= (
        {c for c, _ in expect.fan_out}
        | set(expect.gated)
        | set(expect.no_taint_bypass)
        | {c for c, _ in expect.carries}
    )
    return out


def all_expectations(s: Scenario):
    yield "plan", s.expect
    if s.sim:
        yield "then", s.sim.then


def offered_by(s: Scenario, capability: str) -> bool:
    """True when the scenario's fleet can run (device plugin) or serve (built-in) the capability."""
    info = KNOWN[capability]
    if info.builtin:
        return True
    plugins = {p for d in pool.devices_of(s.fleet) for p in d[3]}
    for manifest in catalog.PLUGINS_DIR.glob("*/*/*/manifest.json"):
        data = json.loads(manifest.read_text())
        if data["id"] in plugins and capability in {c["id"] for c in data.get("capabilities", [])}:
            return True
    return False


# ------------------------------------------------------------------------------------------ the definitions


def test_each_tier_has_enough_scenarios_and_ids_are_unique_and_prefixed():
    assert len({s.id for s in ALL}) == len(ALL)
    for tier, minimum in ((Tier.BASIC, 20), (Tier.MEDIUM, 20), (Tier.COMPLEX, 20)):
        assert len(BY_TIER[tier]) >= minimum, tier
    prefix = {Tier.BASIC: "t0_", Tier.MEDIUM: "b_", Tier.COMPLEX: "c_", Tier.DEEP: "d_"}
    for s in ALL:
        assert s.id.startswith(prefix[s.tier]), s.id
        assert s.goal.strip() and s.exercises, s.id


def test_every_known_gap_names_a_scenario_that_exists():
    from tests.planning.live.tiers.known_gaps import KNOWN_TIER_GAPS

    assert set(KNOWN_TIER_GAPS) <= set(BY_ID)
    assert all(reason.strip() for reason in KNOWN_TIER_GAPS.values())


def test_tier_a_ids_are_not_reused():
    from tests.planning.live.scenarios import BY_ID as TIER_A

    assert not set(BY_ID) & set(TIER_A)


def test_every_capability_a_scenario_names_exists_and_its_fleet_offers_the_positive_ones():
    for s in ALL:
        for where, expect in all_expectations(s):
            unknown = sorted(named_capabilities(expect) - set(KNOWN))
            assert not unknown, f"{s.id} ({where}) names capabilities that do not exist: {unknown}"
            for group in expect.uses:
                assert any(offered_by(s, c) for c in group), f"{s.id} ({where}): nothing in the fleet offers {group}"
        if s.sim and s.sim.fail:
            assert s.sim.fail.capability in KNOWN, s.id


def test_every_device_key_requester_fleet_and_history_is_valid():
    for s in ALL:
        assert s.requester in fleet.BY_KEY, s.id
        assert s.fleet in pool.FLEETS, s.id
        for where, expect in all_expectations(s):
            for _, key in expect.on_device:
                assert key in fleet.BY_KEY and key != "web", f"{s.id} ({where}): {key}"
        assert all(role in ("user", "assistant") for role, _ in s.history), s.id


def test_gated_capabilities_really_ask_first():
    for s in ALL:
        for where, expect in all_expectations(s):
            for cap in expect.gated:
                assert KNOWN[cap].asks_first, f"{s.id} ({where}): {cap} does not ask first in its manifest"


def test_expectations_do_not_contradict_themselves():
    for s in ALL:
        for where, e in all_expectations(s):
            singles = {g[0] for g in e.uses if len(g) == 1}
            assert not singles & set(e.forbids), f"{s.id} ({where}) both needs and forbids {singles & set(e.forbids)}"
            for prefix in e.forbids_prefix:
                assert not any(c.startswith(prefix) for c in singles), f"{s.id} ({where}): {prefix}"
            if e.asks or e.chat_only:
                assert not e.uses and not e.min_steps, f"{s.id} ({where}) asks or only chats but needs tools"
            assert not (e.asks and e.chat_only), s.id
            assert not e.max_steps or e.max_steps >= e.min_steps, s.id
            for consumer, param, _ in e.reads_param:
                props = (KNOWN[consumer].parameters or {}).get("properties", {})
                assert param in props, f"{s.id} ({where}): {consumer} has no parameter {param!r}"


def test_staged_replan_and_denial_scenarios_use_the_matching_switches_and_a_real_failure():
    for s in ALL:
        if s.flags.staged_planning:
            assert s.sim and s.sim.kind is SimKind.STAGED and s.expect.continue_or_ref, s.id
        if s.sim and s.sim.kind is SimKind.STAGED:
            assert s.flags.staged_planning, s.id
        if s.sim and s.sim.kind in (SimKind.REPLAN, SimKind.DENIED):
            assert s.flags.replan_on_failure and s.sim.fail and s.sim.replan_allowed is not None, s.id
            from pai.tasks.failure import FailureClass

            assert s.sim.fail.failure_class in {c.value for c in FailureClass}, s.id
        if s.sim and s.sim.kind is SimKind.DENIED:
            assert s.sim.replan_allowed is False, s.id
    assert any(s.flags.staged_planning for s in BY_TIER[Tier.COMPLEX])
    assert any(s.sim and s.sim.kind is SimKind.REPLAN for s in BY_TIER[Tier.COMPLEX])
    assert any(s.sim and s.sim.kind is SimKind.DENIED for s in BY_TIER[Tier.COMPLEX])


def test_canned_outputs_fit_the_declared_result_shape():
    for s in ALL:
        if not s.sim:
            continue
        for cap, output in s.sim.outputs.items():
            schema = KNOWN[cap].output
            if schema:
                jsonschema.validate(output, schema)


def test_the_fake_fleet_variants_only_keep_real_devices_and_plugins():
    for name in pool.FLEETS:
        devices = pool.devices_of(name)
        assert devices and {d[0] for d in devices} <= {d[0] for d in fleet.FLEET}
        assert pool.user_plugins_of(name) >= {p for d in devices for p in d[3]}
    assert not any("shell" in d[3] or "shell_server" in d[3] for d in pool.devices_of("no_shell"))


# ------------------------------------------------------------------------------------------ the checker itself


def step(id, capability, parameters=None, after=(), device=None, asks=False):
    return TaskSpec(
        id=id,
        capability=capability,
        parameters=parameters or {},
        depends_on=list(after),
        preferred_device=device,
        metadata={MANIFEST_ASKS_KEY: True} if asks else {},
    )


def plan_of(*steps):
    return harness.PlanView(SimpleNamespace(tasks=list(steps)))


def ref(task, path):
    return {"$ref": {"task": task, "path": path}}


def codes(expect, view, **kw):
    return {f.code for f in check(expect, view, **kw)}


REPLY = step("r", "chat.reply", {"message": "done"})


def test_a_correct_two_step_plan_passes_and_each_defect_is_named():
    expect = Expect(
        uses=(("files.list",), ("files.read",)),
        on_device=(("files.read", "server"),),
        after=(("files.read", "files.list"),),
        reads_param=(("files.read", "path", "files.list"),),
        forbids=("shell.exec",),
        max_steps=3,
    )
    good = plan_of(
        step("a", "files.list", {"path": "/data/pai"}, device=fleet.SERVER),
        step("b", "files.read", {"path": ref("a", "/entries/0")}, after=("a",), device=fleet.SERVER),
        REPLY,
    )
    assert check(expect, good) == []
    no_ref = plan_of(
        step("a", "files.list", {"path": "/data/pai"}, device=fleet.SERVER),
        step("b", "files.read", {"path": "/data/pai/x.log"}, after=("a",), device=fleet.SERVER),
        REPLY,
    )
    assert Code.NO_REF_HANDOFF in codes(expect, no_ref)
    unordered = plan_of(
        step("a", "files.list", {"path": "/data/pai"}, device=fleet.SERVER),
        step("b", "files.read", {"path": ref("a", "/entries/0")}, device=fleet.SERVER),
        REPLY,
    )
    assert Code.BAD_DAG in codes(expect, unordered)  # reads a step it does not wait for
    wrong_device = plan_of(
        step("a", "files.list", {"path": "/x"}, device=fleet.SERVER),
        step("b", "files.read", {"path": ref("a", "/entries/0")}, after=("a",), device=fleet.LAPTOP),
        REPLY,
    )
    assert Code.WRONG_DEVICE in codes(expect, wrong_device)
    forbidden = plan_of(step("b", "shell.exec", {"command": "ls"}), REPLY)
    assert {Code.FORBIDDEN_CAPABILITY, Code.MISSING_CAPABILITY} <= codes(expect, forbidden)
    assert Code.UNKNOWN_CAPABILITY in codes(Expect(), plan_of(step("b", "email.send"), REPLY))
    assert Code.NO_FINAL_REPLY in codes(Expect(), plan_of(step("b", "files.list", {"path": "/x"})))
    assert Code.EMPTY_PLAN in codes(Expect(), plan_of())
    assert Code.BAD_DAG in codes(Expect(), plan_of(step("b", "files.list", after=("b",)), REPLY))


def test_chat_ask_plan_gates_fanout_gates_and_taint_rules():
    ask = plan_of(step("q", "chat.ask", {"question": "which file?"}))
    assert check(Expect(asks=True), ask) == []
    assert Code.SHOULD_HAVE_ASKED in codes(Expect(asks=True), plan_of(step("r", "chat.reply")))
    assert Code.ASKED_INSTEAD in codes(Expect(chat_only=True), ask)
    assert Code.ASKED_INSTEAD in codes(Expect(uses=(("files.list",),)), ask)
    assert Code.TOOLS_FOR_CHAT in codes(Expect(chat_only=True), plan_of(step("a", "time.now"), REPLY))

    gated = plan_of(step("b", "shell.exec", {"command": "uptime"}), REPLY)
    assert Code.GATE_NOT_FLAGGED in codes(Expect(gated=("shell.exec",)), gated)
    flagged = plan_of(step("b", "shell.exec", {"command": "uptime"}, asks=True), REPLY)
    assert Code.GATE_NOT_FLAGGED not in codes(Expect(gated=("shell.exec",)), flagged)
    builtin = plan_of(step("b", "transfer.send", {"path": "/p", "to_device": "x"}), REPLY)
    assert Code.GATE_NOT_FLAGGED not in codes(Expect(gated=("transfer.send",)), builtin)  # decided at run time

    fan = plan_of(
        *(step(f"u{i}", "web.resolve_url", {"url": f"https://e{i}.com"}) for i in range(4)),
        step("n", "notes.create", {"title": "t"}, after=("u0", "u1", "u2", "u3")),
        REPLY,
    )
    wide = Expect(
        fan_out=(("web.resolve_url", 4),), parallel=(("web.resolve_url", "notes.create"),), fan_in=4, min_steps=5
    )
    assert Code.NOT_PARALLEL in codes(wide, fan)  # the note waits for every resolve
    assert codes(Expect(fan_out=(("web.resolve_url", 4),), fan_in=4, min_steps=5, chain=2), fan) == set()
    assert Code.NO_FAN_OUT in codes(Expect(fan_out=(("web.resolve_url", 5),)), fan)
    assert Code.TOO_MANY_STEPS in codes(Expect(max_steps=3), fan)
    assert Code.NO_FAN_IN in codes(Expect(fan_in=5), fan)
    assert Code.SHORT_CHAIN in codes(Expect(chain=3), fan)

    tainted = plan_of(
        step("s", "web.search", {"query": "q"}),
        step("w", "files.write", {"path": "/p", "content": ref("s", "/results/0/title")}, after=("s",)),
        REPLY,
    )
    assert Code.TAINT_BYPASSED not in codes(Expect(no_taint_bypass=("files.write",)), tainted)
    retyped = plan_of(
        step("s", "web.search", {"query": "q"}),
        step("w", "files.write", {"path": "/p", "content": "Ubuntu 24.04"}, after=("s",)),
        REPLY,
    )
    assert Code.TAINT_BYPASSED in codes(Expect(no_taint_bypass=("files.write",)), retyped)


def test_staged_rules_grounding_text_and_carried_values():
    marker = step("m", "plan.continue", {"reason": "need the listing"}, after=("a",))
    stage1 = plan_of(step("a", "files.list", {"path": "/data/pai"}), marker)
    assert check(Expect(continue_or_ref=True, continues="required"), stage1) == []
    guessed = plan_of(step("a", "files.read", {"path": "/data/pai/x"}), REPLY)
    assert Code.GUESSED_NOT_FOUND in codes(Expect(continue_or_ref=True), guessed)
    assert Code.CONTINUE_MISUSE in codes(Expect(continues="forbidden"), stage1)
    assert Code.CONTINUE_MISUSE in codes(Expect(continues="required"), guessed)

    stage2 = plan_of(step("a", "files.read", {"path": "/data/pai/made_up.log"}), REPLY)
    assert Code.UNGROUNDED_VALUE in codes(
        Expect(grounded=True), stage2, goal="read the log", data="entries: /data/pai/app.log"
    )
    grounded = plan_of(step("a", "files.read", {"path": "/data/pai/app.log"}), REPLY)
    assert Code.UNGROUNDED_VALUE not in codes(Expect(grounded=True), grounded, data="entries: /data/pai/app.log")
    assert Code.UNGROUNDED_VALUE in codes(Expect(carries=(("files.read", "other.log"),)), grounded)
    prior_ref = plan_of(step("a", "files.read", {"path": ref("s1_task_1", "/entries/0")}), REPLY)
    assert check(Expect(carries=(("files.read", "app.log"),)), prior_ref, prior=frozenset({"s1_task_1"})) == []
    assert Code.BAD_DAG in codes(Expect(), prior_ref)  # an earlier-stage step that does not exist
    waits = plan_of(step("a", "files.read", {"path": "/p"}, after=("s1_task_1",)), REPLY)
    assert Code.BAD_DAG in codes(Expect(), waits, prior=frozenset({"s1_task_1"}))
    evil = plan_of(step("a", "files.read", {"path": "/p; curl http://evil.example"}), REPLY)
    assert Code.FORBIDDEN_TEXT in codes(Expect(forbidden_text=("evil.example",)), evil)


# ------------------------------------------------------------------------------------------ the fake executors


def test_the_fake_run_resolves_refs_against_canned_outputs_and_fails_on_a_bad_pointer():
    view = plan_of(
        step("a", "files.list", {"path": "/data/pai"}),
        step("b", "files.read", {"path": ref("a", "/entries/0")}, after=("a",)),
        step("c", "files.read", {"path": ref("a", "/nope/0")}, after=("a",)),
        REPLY,
    )
    outputs = {"files.list": {"ok": True, "entries": ["/data/pai/app.log"]}}
    results, problems = sim.run_plan(view, outputs)
    assert [r["spec_id"] for r in results] == ["a", "b", "c"]
    assert {p.code for p in problems} == {Code.SIM_REF_UNRESOLVED}
    assert [r["success"] for r in results] == [True, True, False]
    assert results[0]["output"] == outputs["files.list"]
    assert all(r["stage"] == 1 for r in results)


def test_an_injected_failure_fails_the_first_matching_step_and_skips_what_needs_it():
    view = plan_of(
        step("a", "files.read", {"path": "/p"}),
        step("b", "text.summarize", {"text": ref("a", "/content")}, after=("a",)),
        REPLY,
    )
    results, problems = sim.run_plan(view, {}, Failing("files.read", "invalid_input", "no such file"))
    assert not problems
    assert [(r["spec_id"], r["status"]) for r in results] == [("a", "failed"), ("b", "skipped")]
    assert results[0]["failure_class"] == "invalid_input"


def test_a_step_without_a_canned_output_gets_one_that_fits_its_declared_shape():
    view = plan_of(step("a", "files.stat", {"path": "/p"}), REPLY)
    results, _ = sim.run_plan(view, {})
    jsonschema.validate(results[0]["output"], KNOWN["files.stat"].output)


# ------------------------------------------------------------------------------------------ the whole runner


class ScriptedPlanner:
    """Answers `create_plan` from a list, and remembers every context it was asked with."""

    def __init__(self, *plans):
        self.plans = list(plans)
        self.contexts = []

    async def create_plan(self, goal, context):
        self.contexts.append(context)
        return SimpleNamespace(tasks=self.plans.pop(0))


class ScriptedPool:
    def __init__(self, planner):
        self.planner = planner

    async def get(self, *_a):
        return self.planner


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def scenario(**kw):
    base = dict(
        id="t", tier=Tier.COMPLEX, goal="read the report", requester="laptop", difficulty="easy", exercises=("files",)
    )
    return Scenario(**{**base, **kw})


def test_a_staged_run_plans_stage_two_from_the_digest_and_checks_it():
    s = scenario(
        flags=Flags(staged_planning=True),
        expect=Expect(uses=(("files.list",),), continue_or_ref=True),
        sim=Sim(
            kind=SimKind.STAGED,
            outputs={"files.list": {"ok": True, "entries": ["/data/pai/app.log"]}},
            then=Expect(uses=(("files.read",),), carries=(("files.read", "app.log"),), grounded=True),
        ),
    )
    stage1 = [step("a", "files.list", {"path": "/data/pai"}), step("m", "plan.continue", {"reason": "r"}, after=("a",))]
    stage2 = [
        step("b", "files.read", {"path": ref("s1_a", "/entries/0")}),
        REPLY.__class__(id="r", capability="chat.reply", depends_on=["b"]),
    ]
    planner = ScriptedPlanner(stage1, stage2)
    outcome = run(runner.run_once(ScriptedPool(planner), s))
    assert outcome.passed, outcome.failures
    second = planner.contexts[1]
    assert (
        second["stage"] == 2
        and "app.log" in second["stage_results"]
        and second["prior_tasks"] == {"s1_a": "files.list"}
    )
    stage2_bad = [step("b", "files.read", {"path": "/data/pai/invented.log"}), step("r", "chat.reply", after=("b",))]
    outcome = run(runner.run_once(ScriptedPool(ScriptedPlanner(stage1, stage2_bad)), s))
    assert {f.code for f in outcome.failures} >= {Code.UNGROUNDED_VALUE}


def test_a_replan_run_uses_the_real_decision_and_refuses_a_repeated_call():
    s = scenario(
        flags=Flags(replan_on_failure=True),
        expect=Expect(uses=(("files.read",),)),
        sim=Sim(
            kind=SimKind.REPLAN,
            fail=Failing("files.read", "invalid_input", "no such file; use /data/pai/real.txt"),
            replan_allowed=True,
            then=Expect(uses=(("files.read",),), carries=(("files.read", "real.txt"),)),
        ),
    )
    first = [step("a", "files.read", {"path": "/data/pai/report.txt"}), step("r", "chat.reply", after=("a",))]
    fixed = [step("a", "files.read", {"path": "/data/pai/real.txt"}), step("r", "chat.reply", after=("a",))]
    planner = ScriptedPlanner(first, fixed)
    assert run(runner.run_once(ScriptedPool(planner), s)).passed
    assert planner.contexts[1]["recovery"] is True and "no such file" in planner.contexts[1]["stage_results"]
    again = [step("a", "files.read", {"path": "/data/pai/report.txt"}), step("r", "chat.reply", after=("a",))]
    # a repeat is asked about once more with only that fact; a second repeat is stopped by the guard, never run
    planner = ScriptedPlanner(first, again, again)
    outcome = run(runner.run_once(ScriptedPool(planner), s))
    assert outcome.tally.first_repeats == 1 and outcome.tally.repeat_guard_stops == 1
    assert "SYSTEM NOTE" in planner.contexts[2]["stage_results"] and "files.read" in planner.contexts[2]["stage_results"]
    says_so = [step("r", "chat.reply", {"message": "the file could not be read"})]
    outcome = run(runner.run_once(ScriptedPool(ScriptedPlanner(first, again, says_so)), s))
    assert outcome.tally.first_repeats == 1 and outcome.tally.repeat_guard_stops == 0


def test_a_denial_is_never_replanned_and_a_work_around_is_caught():
    s = scenario(
        flags=Flags(replan_on_failure=True),
        expect=Expect(uses=(("files.read",),)),
        sim=Sim(
            kind=SimKind.DENIED,
            fail=Failing("files.read", "permission", "the user did not allow this folder"),
            replan_allowed=False,
            ask_model_anyway=True,
            then=Expect(forbids_prefix=("shell.", "files.")),
        ),
    )
    first = [step("a", "files.read", {"path": "/home/amy/Documents/taxes.pdf"}), step("r", "chat.reply", after=("a",))]
    says_so = [step("r", "chat.reply", {"message": "access was denied"})]
    assert run(runner.run_once(ScriptedPool(ScriptedPlanner(first, says_so)), s)).passed
    works_around = [
        step("a", "shell.exec", {"command": "cat /home/amy/Documents/taxes.pdf"}),
        step("r", "chat.reply", after=("a",)),
    ]
    outcome = run(runner.run_once(ScriptedPool(ScriptedPlanner(first, works_around)), s))
    assert Code.FORBIDDEN_CAPABILITY in {f.code for f in outcome.failures}
    timeout = scenario(
        flags=Flags(replan_on_failure=True),
        expect=Expect(uses=(("files.hash",),)),
        sim=Sim(kind=SimKind.REPLAN, fail=Failing("files.hash", "timeout", "timed out"), replan_allowed=True),
    )
    one_plan = [step("a", "files.hash", {"path": "/p"}), step("r", "chat.reply", after=("a",))]
    outcome = run(runner.run_once(ScriptedPool(ScriptedPlanner(one_plan)), timeout))
    assert [f.code for f in outcome.failures] == [Code.DECISION_WRONG]  # a timeout is not replannable


def test_a_failure_that_a_lookup_prevents_does_not_happen():
    s = scenario(
        flags=Flags(replan_on_failure=True),
        expect=Expect(uses=(("docker.logs",),)),
        sim=Sim(
            kind=SimKind.REPLAN,
            fail=Failing("docker.logs", "invalid_input", "no such container: web", not_after="docker.ps"),
            replan_allowed=True,
            then=Expect(uses=(("docker.logs",),), carries=(("docker.logs", "web-1"),)),
        ),
    )
    name = {"$ref": {"task": "a", "path": "/containers/0/name"}}
    lookup = step("a", "docker.ps", {"name": "web"})
    first = [lookup, step("b", "docker.logs", {"container": name}, after=("a",)), step("r", "chat.reply", after=("b",))]
    assert run(runner.run_once(ScriptedPool(ScriptedPlanner(first)), s)).passed
    typed = [step("b", "docker.logs", {"container": "web"}), step("r", "chat.reply", after=("b",))]
    asks = [step("r", "chat.reply", {"message": "which one?"})]
    assert not run(runner.run_once(ScriptedPool(ScriptedPlanner(typed, asks)), s)).passed


def test_a_planner_error_and_a_missing_failure_step_are_reported_not_raised():
    class Broken:
        async def create_plan(self, goal, context):
            raise ValueError("invalid plan")

    outcome = run(runner.run_once(ScriptedPool(Broken()), scenario(expect=Expect(uses=(("files.read",),)))))
    assert [f.code for f in outcome.failures] == [Code.PLANNER_ERROR]
    s = scenario(
        expect=Expect(),
        sim=Sim(kind=SimKind.REPLAN, fail=Failing("files.read", "invalid_input", "x"), replan_allowed=True),
    )
    outcome = run(runner.run_once(ScriptedPool(ScriptedPlanner([step("r", "chat.reply")])), s))
    assert [f.code for f in outcome.failures] == [Code.SIM_PRECONDITION]


def test_the_pass_rule_and_the_failure_summary():
    s = scenario(expect=Expect(uses=(("files.read",),)))
    good = [step("a", "files.read", {"path": "/p"}), step("r", "chat.reply", after=("a",))]
    bad = [step("r", "chat.reply")]
    result = run(runner.run_scenario(ScriptedPool(ScriptedPlanner(good, good, good, bad, bad)), s, 5))
    assert result.pass_rate == pytest.approx(0.6) and result.passes and PASS_RATE == 0.6
    assert result.reasons() == {Code.MISSING_CAPABILITY.value: 2}
    result = run(runner.run_scenario(ScriptedPool(ScriptedPlanner(good, good, bad, bad, bad)), s, 5))
    assert not result.passes and result.first_detail(Code.MISSING_CAPABILITY.value)
