"""Step 6: proposed fixes are text for the user; nothing is executed, switches and approvals are named, recurrence is tracked."""

import pytest

from pai.causal import Ledger, Proposal, build_graph, diagnose, propose


def ev(kind, span, name, ts, parent=None, attrs=None, error=None, dur=None, trace="tr"):
    return {
        "trace_id": trace,
        "span_id": span,
        "parent_span_id": parent,
        "kind": kind,
        "name": name,
        "timestamp": ts,
        "duration_ms": dur,
        "attributes": attrs or {},
        "error": error,
    }


def run(cap, *, error=None, decision=None, count=None, device=None, t0=100.0, trace="tr"):
    ok = error is None
    attrs = {"task_id": "t1", "capability": cap}
    e = [
        ev("trace.start", "root", "chat", t0, attrs={"goal": "g"}, trace=trace),
        ev(
            "span.start",
            "dag",
            "dag.execute",
            t0 + 1,
            "root",
            {"tasks": [{"id": "t1", "capability": cap, "depends_on": []}]},
            trace=trace,
        ),
        ev("span.start", "s1", f"dag.task:{cap}", t0 + 2, "dag", attrs, trace=trace),
        ev(
            "span.end",
            "s1",
            f"dag.task:{cap}",
            t0 + 3,
            "dag",
            dict(attrs, result={"success": ok, "error": error}),
            error=error,
            dur=900,
            trace=trace,
        ),
    ]
    if device:
        e += [
            ev("span.start", "sel", "task_runner.select_device", t0 + 2.1, "s1", {"device_id": device}, trace=trace),
            ev("span.end", "sel", "task_runner.select_device", t0 + 2.2, "s1", {"device_id": device}, trace=trace),
        ]
    if decision is not None:
        e += [
            ev("span.start", "r1", "router.resolve", t0 + 2.1, "s1", {"capability": cap}, trace=trace),
            ev(
                "span.end",
                "r1",
                "router.resolve",
                t0 + 2.2,
                "s1",
                {
                    "capability": cap,
                    "decision": decision,
                    "candidate_count": len(decision.get("candidates") or []) if count is None else count,
                },
                trace=trace,
            ),
        ]
    e.append(
        ev(
            "trace.end",
            "root",
            "chat",
            t0 + 9,
            attrs={"status": "completed" if ok else "failed"},
            error=None if ok else "TaskFailed",
            trace=trace,
        )
    )
    return build_graph(e)


def rejected(reason, device="phone", plugin="camera"):
    return {"candidates": [], "rejected": [{"device": device, "plugin": plugin, "reason": reason}]}


CASES = [
    (rejected("permission not allowed on the device: camera"), "permission_needed", "Allow the permission"),
    (rejected("device offline (offline)"), "device_offline", "Bring the device back online"),
    (rejected("not installed/enabled on device"), "plugin_not_installed", "Install and enable camera"),
    (rejected("1.0.0: requires app >= 2"), "incompatible_version", "Update the app"),
]


@pytest.mark.parametrize("decision,code,title", CASES)
def test_router_causes_get_a_proposal_for_the_user_and_nothing_executable(decision, code, title):
    g = run("camera.capture", error="no target", decision=decision)
    d = diagnose(g)
    props = propose(g, d)
    assert d.root_cause.code == code and props and props[0].title.startswith(title)
    assert all(p.auto_executable is False for p in props) and props[0].device_id == "phone" and props[0].steps


def test_proposals_name_the_switch_or_approval_they_depend_on():
    g = run("camera.capture", error="no target", decision=rejected("not installed/enabled on device"))
    p = propose(g, diagnose(g))[0]
    assert (
        "approve" in p.needs and "remote-install" in p.needs and p.reference.startswith("POST /plugins/camera/install")
    )
    snap_trace = run("files.read", error="not found", device="laptop")
    # remote use off: the proposal says only the owner can change it and that it is audited; the route is a reference only
    from pai_causal.analyzer import Cause, Diagnosis

    cause = Cause("remote_access_off", "m", "h", "task:t1", "device_state", "circumstantial", [])
    d = Diagnosis("tr", "task:t1", cause, "medium", [], [], False, "s")
    rp = propose(snap_trace, d)[0]
    assert "audited" in rp.needs and rp.reference == "PUT /devices/laptop/remote-access" and rp.auto_executable is False


def test_unknown_or_low_diagnoses_get_no_proposal():
    g = run("x.y", error="something odd")
    d = diagnose(g)
    assert d.unknown and propose(g, d) == []
    two = build_graph([])
    assert propose(two, diagnose(two)) == []


def test_another_device_is_suggested_from_the_routers_own_candidates():
    decision = {"candidates": [{"device_id": "laptop"}, {"device_id": "tablet"}], "rejected": []}
    g = run("files.read", error="Device phone did not respond in 30s", decision=decision, count=2, device="phone")
    titles = [p.title for p in propose(g, diagnose(g))]
    assert titles == ["Fix the device, then retry on phone", "Run it on laptop instead"]


def test_the_ledger_tracks_recurrence_from_later_runs_and_dedupes():
    led = Ledger(clock=lambda: 150.0)
    bad = run(
        "camera.capture",
        error="no target",
        decision=rejected("permission not allowed on the device: camera"),
        t0=100.0,
        trace="a",
    )
    props = propose(bad, diagnose(bad))
    led.record("u1", "a", props)
    again = propose(bad, diagnose(bad))
    led.record("u1", "a", again)
    assert len(led.records()) == 1 and again[0].id == props[0].id
    pid = props[0].id
    assert led.evaluate([bad])[0].status == "no later runs"  # nothing after it yet
    fixed = run("camera.capture", t0=200.0, trace="b")  # same capability works later
    out = led.evaluate([bad, fixed])[0]
    assert (out.status, out.later_runs, out.recurrences) == ("stopped", 1, 0)
    again_bad = run(
        "camera.capture",
        error="no target",
        decision=rejected("permission not allowed on the device: camera"),
        t0=300.0,
        trace="c",
    )
    out = led.evaluate([bad, fixed, again_bad])[0]
    assert (out.status, out.later_runs, out.recurrences) == ("recurred", 2, 1)
    other = run("camera.capture", error="no target", decision=rejected("device offline (offline)"), t0=400.0, trace="d")
    assert led.evaluate([bad, other])[0].status == "stopped"  # a different cause is not a recurrence
    assert led.mark_accepted(pid) and led.evaluate([bad], "u1")[0].accepted and not led.mark_accepted("nope")
    assert led.evaluate([bad], "u2") == []


def test_the_ledger_is_bounded():
    led = Ledger(max_records=3)
    for i in range(5):
        led.record("u", f"t{i}", [Proposal(f"p{i}", "device_offline", f"t{i}", [], "x")])
    assert [r.proposal.id for r in led.records()] == ["p2", "p3", "p4"]


def test_why_shows_proposals_and_says_nothing_is_changed_for_you(monkeypatch):
    from pai.orchestration import slash_commands as sc

    out = {
        "found": True,
        "trace_id": "t",
        "goal": "g",
        "unknown": False,
        "confidence": "high",
        "cause": {"code": "device_offline", "message": "The device was offline.", "hint": "old hint"},
        "evidence": ["e"],
        "proposals": [
            {
                "id": "p",
                "title": "Bring the device back online",
                "steps": ["Open the app.", "Ask again."],
                "where": "PAI app",
                "needs": "nothing",
            }
        ],
    }
    text = sc.format_why(out)
    assert "nothing is changed for you" in text and "Bring the device back online" in text and "old hint" not in text
    out["proposals"] = []
    assert "old hint" in sc.format_why(out)
