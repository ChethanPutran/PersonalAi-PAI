"""Step 5: replay and counterfactual probes on recorded routing decisions. Nothing here executes anything."""

import pytest

from pai.causal import EdgeType, Evidence, Probe, build_graph, diagnose, run_replay, verify_cause
from pai.causal.replay import SIDE_EFFECT_PREFIXES, apply_probes, probe_routing, replay_routing


def ev(kind, span, name, ts, parent=None, attrs=None, error=None, dur=None):
    return {
        "trace_id": "tr",
        "span_id": span,
        "parent_span_id": parent,
        "kind": kind,
        "name": name,
        "timestamp": ts,
        "duration_ms": dur,
        "attributes": attrs or {},
        "error": error,
    }


def routed_trace(cap, decision, count=None, error="no target"):
    spec = [{"id": "t1", "capability": cap, "depends_on": []}]
    attrs = {"task_id": "t1", "capability": cap}
    count = len(decision.get("candidates") or []) if count is None else count
    return [
        ev("trace.start", "root", "chat", 0, attrs={"goal": "g"}),
        ev("span.start", "dag", "dag.execute", 1, "root", {"tasks": spec}),
        ev("span.end", "dag", "dag.execute", 9, "root", {"tasks": spec}),
        ev("span.start", "s1", f"dag.task:{cap}", 2, "dag", attrs),
        ev(
            "span.end",
            "s1",
            f"dag.task:{cap}",
            3,
            "dag",
            dict(attrs, result={"success": False, "error": error}),
            error=error,
            dur=1000,
        ),
        ev("span.start", "r1", "router.resolve", 2.1, "s1", {"capability": cap}),
        ev(
            "span.end",
            "r1",
            "router.resolve",
            2.2,
            "s1",
            {"capability": cap, "candidate_count": count, "decision": decision},
        ),
        ev("trace.end", "root", "chat", 10, attrs={"status": "failed"}, error="TaskFailed"),
    ]


def decision(candidates=(), rejected=(), preferred=None):
    return {"preferred_device_id": preferred, "candidates": list(candidates), "rejected": list(rejected)}


PERM = {"device": "phone", "plugin": "camera", "reason": "permission not allowed on the device: camera"}
OFFLINE = {"device": "laptop", "plugin": "files", "reason": "device offline (offline)"}
NOTINST = {"device": "tablet", "plugin": "files", "reason": "not installed/enabled on device"}


def graph(rejected, cap="notes.add", **kw):
    return build_graph(routed_trace(cap, decision(rejected=rejected, **kw)))


def test_lifting_the_blocking_permission_flips_the_outcome_and_verifies_the_cause():
    g = graph([PERM])
    d = diagnose(g, annotate=True)
    assert d.root_cause.code == "permission_needed"
    assert [e.evidence for e in g.edges if e.type == EdgeType.FAILED_BECAUSE] == [Evidence.HYPOTHESIS]
    v = verify_cause(g, d)
    assert v.verified and v.probe == Probe("grant_permission", "phone", "camera")
    assert [e.evidence for e in g.edges if e.type == EdgeType.FAILED_BECAUSE] == [Evidence.VERIFIED_CAUSAL]
    assert any("verified" in line for line in d.evidence)


def test_the_edge_is_created_when_the_graph_had_none():
    g = graph([PERM])
    d = diagnose(g)  # not annotated
    assert verify_cause(g, d).verified
    assert [e.evidence for e in g.edges if e.type == EdgeType.FAILED_BECAUSE] == [Evidence.VERIFIED_CAUSAL]


def test_offline_device_and_missing_plugin_are_testable_too():
    for rej, code, kind in [
        (OFFLINE, "device_offline", "device_online"),
        (NOTINST, "plugin_not_installed", "install_plugin"),
    ]:
        g = graph([rej])
        d = diagnose(g)
        assert d.root_cause.code == code
        v = verify_cause(g, d)
        assert v.verified and v.probe.kind == kind


def test_a_probe_that_changes_nothing_leaves_a_hypothesis():
    g = graph([PERM])
    # another candidate already existed, so the outcome would not have changed: the router was not the blocker
    g2 = build_graph(
        routed_trace("notes.add", decision(candidates=[{"device_id": "x", "plugin_id": "p"}], rejected=[PERM]), count=0)
    )
    v = verify_cause(g2, diagnose(g2))
    assert not v.verified
    assert not any(e.evidence == Evidence.VERIFIED_CAUSAL for e in g2.edges)
    cfs = probe_routing(g, [Probe("device_online", "phone")])  # an unrelated probe
    assert cfs and not cfs[0].flipped and "nothing recorded" in cfs[0].note


def test_only_the_probed_pair_is_lifted():
    g = graph([PERM, OFFLINE])
    node = next(n for n in g.nodes if n.name == "router.resolve")
    after = apply_probes(node, [Probe("grant_permission", "phone")])
    assert (
        after.routed and [c["device_id"] for c in after.candidates] == ["phone"] and after.candidates[0]["hypothetical"]
    )
    assert not apply_probes(node, [Probe("grant_permission", "laptop")]).routed  # wrong device
    assert not apply_probes(node, [Probe("grant_permission", "phone", "other")]).routed  # wrong plugin
    assert (
        len(apply_probes(node, [Probe("grant_permission", "phone"), Probe("device_online", "laptop")]).candidates) == 2
    )


def test_preferred_device_still_wins_the_ranking():
    node = next(n for n in graph([PERM, OFFLINE], preferred="laptop").nodes if n.name == "router.resolve")
    assert apply_probes(node, [Probe("grant_permission", "phone"), Probe("device_online", "laptop")]).device == "laptop"


def test_causes_that_are_not_router_decisions_are_not_replayed():
    g = build_graph(
        routed_trace(
            "files.write", decision(candidates=[{"device_id": "d"}]), count=1, error="Device d did not respond in 30s"
        )
    )
    d = diagnose(g)
    v = verify_cause(g, d)
    assert d.root_cause.code == "device_timeout" and not v.verified and "router" in v.note
    assert not any(e.type == EdgeType.FAILED_BECAUSE for e in g.edges)


def test_replay_reports_where_it_differs_from_the_recorded_run():
    ok = graph([PERM])
    assert replay_routing(ok) == []
    bad = build_graph(
        routed_trace("notes.add", decision(rejected=[PERM]), count=2)
    )  # the run said 2 targets, record lists none
    diffs = replay_routing(bad)
    assert any("found 2 target" in d.what for d in diffs) and any("replay finds no target" in d.what for d in diffs)


def test_side_effect_capabilities_are_described_only_and_nothing_is_executed():
    for cap in ("shell.exec", "files.write", "transfer.send", "input.click"):
        g = graph([PERM], cap=cap)
        cf = probe_routing(g, [Probe("grant_permission", "phone")])[0]
        assert cf.described_only and cf.flipped
    assert not probe_routing(graph([PERM], cap="notes.add"), [Probe("grant_permission", "phone")])[0].described_only
    assert "shell." in SIDE_EFFECT_PREFIXES


def test_probe_parsing_and_run_replay_report():
    assert Probe.parse("grant_permission:phone:camera") == Probe("grant_permission", "phone", "camera")
    assert Probe.parse("device_online:laptop").plugin is None
    for bad in ("nope:phone", "grant_permission", "grant_permission:a:b:c", "grant_permission::x"):
        with pytest.raises(ValueError):
            Probe.parse(bad)
    g = graph([PERM, OFFLINE])
    report = run_replay(g, diagnose(g, annotate=True), [Probe.parse("device_online:laptop")])
    d = report.to_dict()
    assert d["verification"]["verified"] and d["counterfactuals"][0]["flipped"] and d["differences"] == []
