"""Five plan checks found by the live tier C dev scenarios (ISS-0350, ISS-0358 to ISS-0361): a device written as a
parameter, a copy between devices planned on one device, saved text with a concrete text.format outline, a fixed item
taken as "the biggest", and a search the plan forgot. No model: the checks run on hand-written plans."""

import asyncio

import pytest

from pai.planning.coverage import coverage_issues, cross_device_copy_issues
from pai.planning.data_ops import format_outline, superlative_pick_problem
from pai.planning.device_hint import device_in_parameters
from pai.planning.goal_decomposer import GoalDecomposer, ParameterIssue
from pai.planning.lessons import Pitfall, classify
from pai.planning.models import TaskSpec
from pai.planning.output_shapes import text_paths
from pai.planning.plan_verifier import PlanVerifier
from pai.planning.planner import Planner

LAPTOP = {"id": "dev-laptop", "name": "Amy Laptop", "type": "desktop"}
SERVER = {"id": "dev-cat", "name": "catanzaro", "type": "server"}
PHONE = {"id": "dev-phone", "name": "MobilePhone", "type": "mobile"}
DEVICES = [LAPTOP, SERVER, PHONE]

OBJ = {"type": "object", "properties": {"title": {"type": "string"}, "message": {"type": "string"}}}
TEXT_RESULT = {"type": "object", "properties": {"ok": {"type": "boolean"}, "text": {"type": "string"}}}
STATS = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "entries": {"type": "string"},
        "containers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "memory": {"type": "string"},
                    "memory_percent": {"type": "number"},
                    "cpu_percent": {"type": "number"},
                },
            },
        },
    },
}
PS = {
    "type": "object",
    "properties": {
        "containers": {
            "type": "array",
            "items": {"type": "object", "properties": {"name": {"type": "string"}, "state": {"type": "string"}}},
        }
    },
}


def targets(*ids):
    return [{"device_id": i, "plugin_id": "p", "executor_id": "device_executor"} for i in ids]


def caps():
    name_param = {"type": "object", "properties": {"container": {"type": "string"}, "tail": {"type": "integer"}}}
    return {
        "notifications.send": {"parameters": OBJ, "targets": targets("dev-laptop", "dev-phone")},
        "docker.stats": {
            "parameters": {"type": "object", "properties": {}},
            "output": STATS,
            "targets": targets("dev-cat"),
        },
        "docker.ps": {"parameters": {"type": "object", "properties": {}}, "output": PS, "targets": targets("dev-cat")},
        "docker.logs": {"parameters": name_param, "output": TEXT_RESULT, "targets": targets("dev-cat")},
        "data.select": {
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {"type": "array"},
                    "sort_by": {"type": "string"},
                    "order": {"type": "string"},
                    "first": {"type": "integer"},
                },
            },
            "targets": [{"device_id": "self", "plugin_id": "builtin", "executor_id": "builtin_executor"}],
        },
        "chat.reply": {"parameters": {"type": "object", "properties": {}}},
    }


def normalize(raw, goal="", available=None):
    return GoalDecomposer._normalize_tasks(raw, available or caps(), allow_references=True, devices=DEVICES, goal=goal)


def ref(task, path):
    return {"$ref": {"task": task, "path": path}}


# ---------------------------------------------------------------- 1. a device written as a parameter is the step's pin


def test_a_device_named_in_an_undeclared_parameter_becomes_the_steps_device():
    raw = {
        "id": "task_5",
        "capability": "notifications.send",
        "parameters": {"title": "Pharmacy", "message": "saved", "device": "Amy Laptop"},
    }
    (task,) = normalize([raw])
    assert task.preferred_device == "dev-laptop"
    assert task.parameters == {"title": "Pharmacy", "message": "saved"}


def test_the_device_parameter_is_matched_exactly_never_guessed():
    # spacing and case aside, only an exact name or id of ONE online device counts
    assert device_in_parameters({"device": "  amy   laptop "}, OBJ, DEVICES) == ("device", LAPTOP)
    assert device_in_parameters({"target_device": "dev-phone"}, OBJ, DEVICES) == ("target_device", PHONE)
    assert device_in_parameters({"device": "my laptop"}, OBJ, DEVICES) is None  # a kind, not a device
    assert device_in_parameters({"device": "Amy"}, OBJ, DEVICES) is None  # part of a name
    assert device_in_parameters({"where": "Amy Laptop"}, OBJ, DEVICES) is None  # the name does not say device
    twins = [LAPTOP, {**LAPTOP, "id": "dev-laptop-2"}]
    assert device_in_parameters({"device": "Amy Laptop"}, OBJ, twins) is None  # ambiguous
    declared = {"type": "object", "properties": {"to_device": {"type": "string"}}}
    assert device_in_parameters({"to_device": "Amy Laptop"}, declared, DEVICES) is None  # a real parameter
    assert device_in_parameters({"device": "Amy Laptop"}, {"type": "object"}, DEVICES) is None  # nothing declared


def test_a_different_pin_wins_and_a_device_that_cannot_do_it_leaves_the_parameter():
    raw = {
        "id": "t1",
        "capability": "notifications.send",
        "device": "MobilePhone",
        "parameters": {"title": "x", "message": "y", "device": "Amy Laptop"},
    }
    (task,) = normalize([raw])
    assert task.preferred_device == "dev-phone" and task.parameters["device"] == "Amy Laptop"
    same = {**raw, "device": "dev-laptop"}
    (task,) = normalize([same])
    assert task.preferred_device == "dev-laptop" and "device" not in task.parameters  # the repeat is dropped
    on_server = {"id": "t1", "capability": "notifications.send", "parameters": {"title": "x", "device": "catanzaro"}}
    (task,) = normalize([on_server])  # catanzaro does not offer notifications.send: no pin, no question
    assert task.preferred_device is None and task.parameters["device"] == "catanzaro"


# ---------------------------------------------------------------- 2. a copy between two devices needs transfer.send


def step(task_id, capability, device=None, **params):
    return TaskSpec(id=task_id, capability=capability, parameters=params, preferred_device=device)


COPY_GOAL = "Copy a.pdf, b.pdf and c.pdf from my laptop's Documents folder to my phone's Documents folder."


def test_a_copy_from_one_device_to_another_planned_as_files_copy_is_sent_back_to_transfer_send():
    plan = [
        step(f"task_{n}", "files.copy", "dev-laptop", source=f"/home/amy/Documents/{f}", destination="/x")
        for n, f in enumerate(("a.pdf", "b.pdf", "c.pdf"), 1)
    ]
    (issue,) = cross_device_copy_issues(COPY_GOAL, plan, DEVICES)
    assert "task_1, task_2, task_3" in issue and "transfer.send" in issue and "to_device" in issue
    assert classify([issue]) == [Pitfall.MISSING_STEP]
    named_by_name = "Copy report.pdf from Amy Laptop to MobilePhone"
    assert cross_device_copy_issues(named_by_name, plan[:1], DEVICES)


def test_a_copy_next_to_the_transfer_is_still_refused_and_told_to_send_the_originals():
    plan = [
        step(
            "task_1",
            "files.copy",
            "dev-laptop",
            source="/home/amy/Documents/a.pdf",
            destination="/home/amy/Documents/a.pdf",
        ),
        step("task_2", "transfer.send", path="documents/a.pdf", to_device="MobilePhone"),
    ]
    (issue,) = cross_device_copy_issues(COPY_GOAL, plan, DEVICES)
    assert "Steps task_1:" in issue and "drop the files.copy steps" in issue


def test_a_copy_on_one_device_or_a_plan_that_only_transfers_is_left_alone():
    copy = [step("task_1", "files.copy", "dev-laptop", source="/a", destination="/b")]
    assert cross_device_copy_issues("Copy /a to /b on my laptop", copy, DEVICES) == []
    # two devices named, but the second is only told: no copy goes to it
    assert cross_device_copy_issues("Copy /a to /b on my laptop and notify my phone", copy, DEVICES) == []
    sent = [step("task_2", "transfer.send", path="/a", to_device="MobilePhone")]
    assert cross_device_copy_issues(COPY_GOAL, sent, DEVICES) == []
    # transfer.send not offered to this user: pointing at it would not help
    assert cross_device_copy_issues(COPY_GOAL, copy, DEVICES, offered={"files.copy"}) == []


class _Decomposer:
    def __init__(self, devices, *plans):
        self.devices, self.plans, self.calls = devices, list(plans), []

    async def decompose(self, goal, context=None, *, _show_all=False):
        self.calls.append((context or {}).get("plan_feedback"))
        return self.plans.pop(0)

    async def _online_devices(self, user_id):
        return self.devices


def _planner(decomposer):
    p = Planner.__new__(Planner)
    p._event_bus = None
    p.goal_decomposer = decomposer
    p.verifier = PlanVerifier(None)

    async def _noop(*a, **k):
        return None

    p._publish = _noop
    return p


def test_the_planner_replans_a_cross_device_copy_once_and_rejects_it_if_it_stays():
    def copies():
        return [step("task_1", "files.copy", "dev-laptop", source="/home/amy/Documents/a.pdf", destination="/x")]

    def sends():
        return [step("task_1", "transfer.send", path="/home/amy/Documents/a.pdf", to_device="MobilePhone")]

    dec = _Decomposer(DEVICES, copies(), sends())
    plan = asyncio.run(_planner(dec).create_plan(COPY_GOAL, {"user_id": "u"}))
    assert plan.tasks[0].capability == "transfer.send"
    assert len(dec.calls) == 2 and "transfer.send" in dec.calls[1][0]
    dec = _Decomposer(DEVICES, copies(), copies())
    with pytest.raises(ValueError, match="copies a file inside ONE device"):
        asyncio.run(_planner(dec).create_plan(COPY_GOAL, {"user_id": "u"}))


# ---------------------------------------------------------------- 3. saved text: a text.format outline on real paths


def test_the_saved_text_correction_shows_a_text_format_step_over_the_real_result_fields():
    available = {
        "git.status": {
            "output": {**TEXT_RESULT, "properties": {**TEXT_RESULT["properties"], "branch": {"type": "string"}}}
        },
        "git.log": {"output": TEXT_RESULT},
        "git.diff": {"output": TEXT_RESULT},
        "text.format": {"output": TEXT_RESULT},
    }
    plan = [
        step("task_1", "git.status"),
        step("task_2", "git.log"),
        step("task_3", "git.diff"),
        TaskSpec(id="task_4", capability="files.write", parameters={"path": "/tmp/pai/audit.md", "content": "Audit"},
                 depends_on=["task_1", "task_2", "task_3"]),
    ]  # fmt: skip
    issue = ParameterIssue(task_id="task_4", capability="files.write", parameter="content", reason="missing")
    text = GoalDecomposer._invented_result_feedback(issue, plan, available)
    assert '"capability": "text.format"' in text
    for task_id, name in (("task_1", "status"), ("task_2", "log"), ("task_3", "diff")):
        assert f'"{name}": {{"$ref": {{"task": "{task_id}", "path": "/text"}}}}' in text
        assert f"{{{name}}}" in text
    assert '"content": {"$ref": {"task": "task_text", "path": "/text"}}' in text
    # without text.format offered (or with no declared text result) the note stays the generic one
    plain = GoalDecomposer._invented_result_feedback(
        issue, plan, {k: v for k, v in available.items() if k != "text.format"}
    )
    assert "text.format step:" not in plain and "writes text that an earlier step is meant to produce" in plain


def test_the_outline_uses_unique_names_and_skips_steps_without_a_declared_text():
    sources = [("t1", "files.read", TEXT_RESULT), ("t2", "files.read", TEXT_RESULT), ("t3", "x.y", None)]
    outline = format_outline("t4", "body", sources)
    assert '"read": {"$ref": {"task": "t1"' in outline and '"read_2": {"$ref": {"task": "t2"' in outline
    assert '"t3"' not in outline
    assert format_outline("t4", "body", [("t3", "x.y", None)]) is None
    assert (
        text_paths({"type": "object", "properties": {"ok": {"type": "boolean"}, "message": {"type": "string"}}}) == []
    )
    assert (
        text_paths({"type": "object", "properties": {"summary": {"type": "string"}, "text": {"type": "string"}}})[0]
        == "/text"
    )


def test_without_feeding_steps_the_earlier_tool_steps_are_used():
    plan = [step("task_1", "git.log"), step("task_2", "files.write", path="/a", content="x")]
    feeding = GoalDecomposer._feeding_steps("task_2", plan)
    assert [t.id for t in feeding] == ["task_1"]


# ---------------------------------------------------------------- 4. "the biggest" is picked in code, not item 0


BUSIEST = (
    "List the running docker containers on my server and show the last 30 log lines of the one using the most memory."
)


def test_item_zero_of_an_unsorted_list_as_the_most_is_refused_with_a_data_select_outline():
    raw = [
        {"id": "task_1", "capability": "docker.stats", "parameters": {}},
        {"id": "task_2", "capability": "docker.logs",
         "parameters": {"tail": 30, "container": ref("task_1", "/containers/0/name")}},
    ]  # fmt: skip
    with pytest.raises(ValueError) as err:
        normalize(raw, goal=BUSIEST)
    text = str(err.value)
    assert "data.select" in text and '"path": "/containers"' in text and "memory_percent" in text
    assert "/first/name" in text


def test_a_ranked_pick_through_data_select_or_a_goal_without_ranking_passes():
    picked = [
        {"id": "task_1", "capability": "docker.stats", "parameters": {}},
        {"id": "task_2", "capability": "data.select",
         "parameters": {"items": ref("task_1", "/containers"), "sort_by": "memory_percent", "order": "desc", "first": 1}},
        {"id": "task_3", "capability": "docker.logs", "parameters": {"container": ref("task_2", "/first/name")}},
    ]  # fmt: skip
    assert [t.capability for t in normalize(picked, goal=BUSIEST)][-1] == "docker.logs"
    first = [
        {"id": "task_1", "capability": "docker.stats", "parameters": {}},
        {"id": "task_2", "capability": "docker.logs", "parameters": {"container": ref("task_1", "/containers/0/name")}},
    ]
    assert normalize(first, goal="Show the logs of the first container on my server")
    # "at most" is a limit, not a ranking
    assert normalize(first, goal="Show at most 30 log lines of the first container")


def test_no_data_select_hint_without_a_field_to_rank_by_a_sorted_producer_or_data_select_itself():
    # docker.ps items have no number to rank by: nothing to point at
    assert superlative_pick_problem(BUSIEST, "docker.ps", {}, PS, "task_1", "/containers/0/name") is None
    # the producer was asked to sort (files.list sort=size): item 0 IS the biggest
    assert (
        superlative_pick_problem(BUSIEST, "docker.stats", {"sort": "memory"}, STATS, "t", "/containers/0/name") is None
    )
    assert superlative_pick_problem(BUSIEST, "data.select", {}, STATS, "t", "/containers/0/name") is None
    assert superlative_pick_problem(BUSIEST, "docker.stats", {}, STATS, "t", "/containers") is None  # the whole list
    # data.select not offered: the check does not run
    available = {k: v for k, v in caps().items() if k != "data.select"}
    raw = [
        {"id": "task_1", "capability": "docker.stats", "parameters": {}},
        {"id": "task_2", "capability": "docker.logs", "parameters": {"container": ref("task_1", "/containers/0/name")}},
    ]
    assert normalize(raw, goal=BUSIEST, available=available)


def test_a_path_that_does_not_exist_still_names_the_real_fields():
    raw = [
        {"id": "task_1", "capability": "docker.stats", "parameters": {}},
        {"id": "task_2", "capability": "docker.logs", "parameters": {"container": ref("task_1", "/stats/0/name")}},
    ]
    with pytest.raises(ValueError, match=r"Fields that exist: .*/containers/0/name"):
        normalize(raw, goal=BUSIEST)


# ---------------------------------------------------------------- 5. a search the goal asks for


PAPERS = (
    "Find 3 recent papers about diffusion models, summarize them, save the summary in a note called Diffusion and "
    "also write it to /tmp/pai/diffusion.md on my server, then notify me."
)
OFFERED = {"research.search_papers", "web.search", "notes.search", "notes.create", "files.write", "notifications.send"}


def test_a_research_goal_planned_without_a_search_step_is_a_coverage_gap():
    plan = [step("task_1", "notes.search", query="diffusion models"), step("task_2", "notes.create", title="Diffusion")]
    gaps = coverage_issues(PAPERS, plan, OFFERED)
    assert any("research.search_papers" in g and "web.search" in g for g in gaps)
    assert classify([g for g in gaps if "search" in g]) == [Pitfall.MISSING_STEP]
    for goal in (
        "Search the web for the opening hours of the museum",
        "look up online who won",
        "do some research on X",
    ):
        assert coverage_issues(goal, plan, OFFERED), goal


def test_a_plan_that_searches_or_a_goal_about_the_users_own_data_has_no_search_gap():
    searched = [step("task_1", "research.search_papers", query="diffusion"), step("task_2", "notes.create", title="D")]
    assert not [g for g in coverage_issues(PAPERS, searched, OFFERED) if "web or in research papers" in g]
    own = [step("task_1", "notes.search", query="x")]
    for goal in ("Search my notes for diffusion", "find the paper folder on my laptop", "list my papers"):
        assert not [g for g in coverage_issues(goal, own, OFFERED) if "web or in research papers" in g], goal
    # nobody offers a search: not a gap to re-plan (the reply says it was not done)
    assert not [g for g in coverage_issues(PAPERS, own, {"notes.search"}) if "web or in research papers" in g]
