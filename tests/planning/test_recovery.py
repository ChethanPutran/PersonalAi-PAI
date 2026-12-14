"""When a failed plan may be replaced, what carries over, and the no-repeat rule."""

import pytest

from pai.planning.models import TaskSpec
from pai.planning.recovery import (
    REPLAN_NOTE_CAPABILITY,
    carried_after_failure,
    failed_steps,
    failure_class_of,
    fingerprint,
    repeated_calls,
    replan_decision,
)
from pai.planning.staging import stage_digest


def entry(spec_id, cap="files.read", ok=True, error=None, cls=None, status=None, output=None):
    e = {
        "spec_id": spec_id,
        "task_id": f"rt-{spec_id}",
        "capability": cap,
        "success": ok,
        "error": error,
        "output": output,
    }
    if cls:
        e["failure_class"] = cls
    if status:
        e["status"] = status
    return e


def result(*entries, status="failed"):
    return {"status": status, "results": list(entries)}


def spec(i, cap, params=None):
    return TaskSpec(id=i, name=i, input="", type="one_shot", capability=cap, parameters=params or {})


def test_skipped_and_chat_entries_are_not_failures():
    r = result(
        entry("a"),
        entry("b", ok=False, error="x", cls="invalid_input"),
        {"task_id": "c", "status": "skipped", "capability": "files.read", "error": "dependency failed"},
        {"task_id": "chat1", "status": "failed", "capability": "chat.reply", "error": "model down"},
    )
    assert [f["spec_id"] for f in failed_steps(r)] == ["b"]


@pytest.mark.parametrize("cls", ["invalid_input", "missing_dependency", "verification_failed", "plan_error"])
def test_a_failure_of_the_call_itself_may_be_replanned(cls):
    d = replan_decision(result(entry("a", ok=False, error="x", cls=cls)), replans_used=0, max_replans=1)
    assert d.allowed and [f["spec_id"] for f in d.failed] == ["a"]


@pytest.mark.parametrize(
    "cls",
    [
        "permission",
        "timeout",
        "device_lost",
        "network",
        "rate_limit",
        "transient",
        "resource_exhausted",
        "executor_unavailable",
        "external_service",
        "unknown",
    ],
)
def test_every_other_kind_of_failure_is_never_replanned(cls):
    d = replan_decision(result(entry("a", ok=False, error="x", cls=cls)), replans_used=0, max_replans=1)
    assert not d.allowed and "not fixed by a different plan" in d.reason


def test_one_step_that_may_not_be_replanned_blocks_the_whole_replan():
    r = result(
        entry("a", ok=False, error="bad", cls="invalid_input"), entry("b", ok=False, error="no", cls="permission")
    )
    d = replan_decision(r, replans_used=0, max_replans=2)
    assert not d.allowed and "permission" in d.reason and "b" in d.reason  # a denial is never worked around


def test_the_budget_is_enforced_and_a_run_without_failures_is_not_replanned():
    r = result(entry("a", ok=False, error="bad", cls="invalid_input"))
    assert not replan_decision(r, replans_used=1, max_replans=1).allowed
    assert not replan_decision(r, replans_used=0, max_replans=0).allowed
    ok = replan_decision(result(entry("a"), status="completed"), replans_used=0, max_replans=1)
    assert not ok.allowed and ok.reason == "no step failed"


def test_without_a_recorded_class_the_error_text_is_classified():
    assert failure_class_of({"error": "Verification failed: the listing is empty"}).value == "verification_failed"
    assert failure_class_of({"error": "invalid parameter 'path'"}).value == "invalid_input"
    assert failure_class_of({"error": "Authorization denied: policy"}).value == "permission"
    assert failure_class_of({"failure_class": "not-a-class", "error": "no space left"}).value == "resource_exhausted"
    assert failure_class_of({}).value == "unknown"


def test_a_replacement_that_repeats_a_failed_call_is_caught_but_a_changed_one_is_not():
    failed = [spec("a", "files.read", {"path": "/x"}), spec("b", "web.search", {"query": "q"})]
    same = [spec("n1", "files.read", {"path": "/x"}), spec("n2", "chat.reply")]
    changed = [
        spec("n1", "files.read", {"path": "/y"}),
        spec("n2", "files.list", {"path": "/x"}),
        spec("n3", "chat.reply"),
    ]
    assert repeated_calls(same, failed) == ["n1"]
    assert repeated_calls(changed, failed) == []
    assert fingerprint("a", {"x": 1, "y": 2}) == fingerprint("a", {"y": 2, "x": 1})
    assert fingerprint("a", {"x": {"$ref": {"task": "t", "path": "/p"}}}) != fingerprint("a", {"x": "1"})


def test_the_replacement_carries_what_worked_plus_a_note_and_never_the_failed_step():
    r = result(
        entry("a", "files.list", output={"entries": ["/a"]}),
        entry("b", ok=False, error="invalid parameter 'path'", cls="invalid_input"),
        {"task_id": "c", "status": "skipped", "capability": "files.read", "error": "dependency failed: ['b']"},
        {"task_id": "chat1", "status": "completed", "capability": "chat.reply", "reply": "old"},
    )
    failed = failed_steps(r)
    carried = carried_after_failure(r, failed)
    assert carried["failed"] == [] and carried["completed"] == ["a"]
    kinds = [(x["capability"], x.get("spec_id")) for x in carried["results"]]
    assert kinds == [("files.list", "a"), (REPLAN_NOTE_CAPABILITY, None)]
    note = carried["results"][-1]
    assert note["output"]["replaced_steps"] == ["b"] and "invalid parameter" in note["output"]["why"][0]


def test_the_digest_the_planner_sees_names_the_failure_class():
    r = result(
        entry("a", "files.list", output={"entries": ["/a"]}),
        entry("b", ok=False, error="invalid parameter 'path'", cls="invalid_input"),
    )
    digest = stage_digest(r["results"])
    assert (
        "a (files.list) returned" in digest
        and "b (files.read): did not succeed (invalid_input): invalid parameter" in digest
    )


from pai.planning.recovery import rename_tasks, replan_stage


def test_replacement_steps_get_unique_ids_and_every_dependency_and_reference_follows():
    a = spec("task_1", "files.list", {"path": "/x"})
    b = TaskSpec(
        id="task_2",
        name="b",
        input="",
        type="one_shot",
        capability="files.read",
        depends_on=["task_1"],
        parameters={
            "path": {"$ref": {"task": "task_1", "path": "/entries/0"}},
            "nested": {"x": [{"$ref": {"task": "task_1"}}, "plain"]},
            "other": {"$ref": {"task": "elsewhere", "path": "/p"}},
        },
    )
    out = rename_tasks([a, b], "r1_")
    assert [t.id for t in out] == ["r1_task_1", "r1_task_2"] and out[1].depends_on == ["r1_task_1"]
    assert out[1].parameters["path"] == {"$ref": {"task": "r1_task_1", "path": "/entries/0"}}
    assert (
        out[1].parameters["nested"]["x"][0] == {"$ref": {"task": "r1_task_1"}}
        and out[1].parameters["nested"]["x"][1] == "plain"
    )
    assert out[1].parameters["other"] == {"$ref": {"task": "elsewhere", "path": "/p"}}  # not one of ours: untouched
    assert b.id == "task_2" and b.depends_on == ["task_1"]  # the originals are not changed


def test_replacement_stages_never_collide_with_staged_planning_stages():
    assert [replan_stage(1, 1), replan_stage(2, 1), replan_stage(1, 2)] == [101, 102, 201]
    assert not ({replan_stage(s, n) for s in (1, 2, 3, 4) for n in (1, 2, 3)} & {1, 2, 3, 4})


def test_a_failed_step_shows_the_call_it_made_so_the_replacement_can_change_it():
    """ISS-0318: the planner repeated the failed call because the failure text named nothing to change."""
    bad = entry("task_1", "files.read", ok=False, error="invalid parameter 'path'", cls="invalid_input")
    ran = [spec("task_1", "files.read", {"path": "/data/pai/report.txt"})]
    digest = stage_digest([bad], ran)
    assert 'the call was files.read {"path": "/data/pai/report.txt"}' in digest
    assert "the call was" not in stage_digest([bad])  # without the specs the digest is as before
    ok = entry("task_2", "files.stat", output={"size": 3})
    assert "the call was" not in stage_digest([ok], [spec("task_2", "files.stat", {"path": "/x"})])  # only failures
    long = [spec("task_1", "files.read", {"path": "/" + "a" * 900})]
    assert len(stage_digest([bad], long).splitlines()[0]) < 700
