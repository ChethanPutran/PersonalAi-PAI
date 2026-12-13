from pai.plans.timeline import build_timeline


def _p(i, stage, status, outcome=None, kind="initial", tasks=("a", "b")):
    return {
        "id": i,
        "stage": stage,
        "version": 1,
        "kind": kind,
        "status": status,
        "goal": "g",
        "outcome": outcome,
        "created_at": stage,
        "updated_at": stage + 0.5,
        "tasks": [
            {"id": t, "name": t, "capability": "x.y", "depends_on": [], "parameters": {"secret": "s3"}} for t in tasks
        ],
    }


def test_step_status_from_outcome_and_plan_status():
    t = build_timeline([_p("p1", 1, "failed", {"completed": ["a"], "failed": ["b"]})])
    assert [s["status"] for s in t["stages"][0]["steps"]] == ["completed", "failed"]
    assert (t["steps_completed"], t["steps_failed"], t["status"]) == (1, 1, "failed")


def test_running_cancelled_and_interrupted_plans():
    live = build_timeline([_p("p", 1, "executing")])["stages"][0]
    assert live["ended_at"] is None and {s["status"] for s in live["steps"]} == {"pending"}
    assert {s["status"] for s in build_timeline([_p("p", 1, "cancelled")])["stages"][0]["steps"]} == {"cancelled"}
    assert {s["status"] for s in build_timeline([_p("p", 1, "interrupted")])["stages"][0]["steps"]} == {"interrupted"}


def test_stages_are_ordered_titled_and_parameters_left_out():
    t = build_timeline([_p("p2", 2, "completed", kind="replan"), _p("p1", 1, "superseded")])
    assert [s["plan_id"] for s in t["stages"]] == ["p1", "p2"]
    assert t["stages"][1]["title"] == "Re-planned after a failure"
    assert "s3" not in str(t)
    assert build_timeline([]) == {"stages": [], "status": None, "steps_completed": 0, "steps_failed": 0}
