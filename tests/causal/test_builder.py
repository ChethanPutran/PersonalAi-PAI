import json

from pai.causal import EdgeType, Evidence, NodeKind, NodeStatus, build_graph, build_graph_from_file, load_events


def ev(kind, span, name, ts, parent=None, attrs=None, error=None, dur=None):
    return {"trace_id": "tr1", "span_id": span, "parent_span_id": parent, "kind": kind, "name": name,
            "timestamp": ts, "duration_ms": dur, "attributes": attrs or {}, "error": error}


def failing_trace():
    """search(t1) ok -> summarise(t2) ok -> save(t3) fails; t4 depends on t3 and never ran."""
    specs = [
        {"id": "t1", "capability": "web.search", "depends_on": []},
        {"id": "t2", "capability": "llm_reason", "depends_on": ["t1"]},
        {"id": "t3", "capability": "files.write", "depends_on": ["t2"]},
        {"id": "t4", "capability": "chat.reply", "depends_on": ["t3"]},
    ]
    e = [ev("trace.start", "root", "chat", 0, attrs={"goal": "save a summary"})]
    e += [ev("span.start", "dag", "dag.execute", 1, "root", {"tasks": specs}),
          ev("span.end", "dag", "dag.execute", 9, "root", {"tasks": specs}, dur=8000)]
    for i, (sid, cap) in enumerate([("s1", "web.search"), ("s2", "llm_reason"), ("s3", "files.write")], start=1):
        failed = sid == "s3"
        attrs = {"task_id": f"t{i}", "capability": cap}
        end_attrs = dict(attrs, result={"success": not failed, "error": "EACCES" if failed else None})
        e.append(ev("span.start", sid, f"dag.task:{cap}", 1 + i, "dag", attrs))
        e.append(ev("span.end", sid, f"dag.task:{cap}", 2 + i, "dag", end_attrs, dur=1000))
    e.append(ev("span.start", "r3", "router.resolve", 4.1, "s3", {"capability": "files.write"}))
    e.append(ev("span.end", "r3", "router.resolve", 4.2, "s3", {"candidate_count": 1}, dur=100))
    e.append(ev("tool.result", "s3", "tool:files.write", 4.5, None, {"capability": "files.write"}, error="EACCES"))
    e.append(ev("trace.end", "root", "chat", 10, attrs={"status": "failed"}, error="TaskFailed", dur=10000))
    return e


def test_builds_goal_task_and_decision_nodes():
    g = build_graph(failing_trace())
    assert g.trace_id == "tr1"
    assert g.node("root").kind == NodeKind.GOAL and g.node("root").status == NodeStatus.FAILED
    assert g.node("task:t1").kind == NodeKind.TASK
    assert g.node("r3").kind == NodeKind.DECISION


def test_failed_task_found_by_result_even_without_a_span_error():
    g = build_graph(failing_trace())
    assert g.node("task:t3").status == NodeStatus.FAILED and g.node("task:t3").error == "EACCES"
    assert g.node("task:t2").status == NodeStatus.OK


def test_plan_edges_and_unrun_task_are_skipped_with_reason():
    g = build_graph(failing_trace())
    dep = {(e.source, e.target) for e in g.edges if e.type == EdgeType.DEPENDS_ON}
    assert dep == {("task:t1", "task:t2"), ("task:t2", "task:t3"), ("task:t3", "task:t4")}
    t4 = g.node("task:t4")
    assert t4.status == NodeStatus.SKIPPED and "task:t3" in t4.error


def test_ancestors_of_a_failure_are_its_possible_causes_nearest_first():
    g = build_graph(failing_trace())
    ids = [n.id for n in g.ancestors("task:t3", [EdgeType.DEPENDS_ON])]
    assert ids == ["task:t2", "task:t1"]
    assert "root" in [n.id for n in g.ancestors("task:t3")]
    assert {n.id for n in g.descendants("task:t3")} >= {"task:t4", "r3"}


def test_tool_error_event_becomes_a_failed_observation_produced_by_its_task():
    g = build_graph(failing_trace())
    obs = [n for n in g.nodes if n.kind == NodeKind.OBSERVATION]
    assert len(obs) == 1 and obs[0].status == NodeStatus.FAILED and obs[0].error == "EACCES"
    assert [p.id for p in g.parents(obs[0].id, [EdgeType.PRODUCED])] == ["task:t3"]
    assert obs[0] in g.failures()


def test_edges_carry_evidence_level():
    g = build_graph(failing_trace())
    assert {e.evidence for e in g.edges} == {Evidence.VERIFIED_DEPENDENCY}


def test_unfinished_span_and_unknown_dependency_and_retry():
    e = [ev("trace.start", "root", "chat", 0),
         ev("span.start", "dag", "dag.execute", 1, "root", {"tasks": [{"id": "a", "capability": "x", "depends_on": ["ghost"]}]}),
         ev("span.start", "p1", "dag.task:x", 2, "dag", {"task_id": "a"}),
         ev("span.end", "p1", "dag.task:x", 3, "dag", {"task_id": "a"}, error="Timeout", dur=1),
         ev("span.start", "p2", "dag.task:x", 4, "dag", {"task_id": "a"})]
    g = build_graph(e)
    assert g.node("root").status == NodeStatus.UNFINISHED
    assert g.node("task:a").status == NodeStatus.FAILED and g.node("task:a").attributes["unknown_deps"] == ["ghost"]
    retry = g.node("task:a#2")
    assert retry.status == NodeStatus.UNFINISHED and retry.attributes["attempt"] == 2


def test_orphan_parent_attaches_to_root_and_garbage_is_survivable(tmp_path):
    p = tmp_path / "t.jsonl"
    lines = [json.dumps(ev("trace.start", "root", "chat", 0)),
             json.dumps(ev("span.start", "x", "memory.recall", 1, "missing-parent")), "{not json", ""]
    p.write_text("\n".join(lines))
    assert len(load_events(p)) == 2
    g = build_graph_from_file(p)
    assert [n.id for n in g.parents("x")] == ["root"]


def test_cycle_safe_and_to_dict_roundtrips():
    g = build_graph(failing_trace())
    d = g.to_dict()
    json.dumps(d)
    assert len(d["nodes"]) == len(g.nodes) and len(d["edges"]) == len(g.edges)
    assert g.ancestors("nope") == []
