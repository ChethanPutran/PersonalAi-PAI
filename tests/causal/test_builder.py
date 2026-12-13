import json

from pai.causal import EdgeType, Evidence, NodeKind, NodeStatus, build_graph, build_graph_from_file, load_events


def ev(kind, span, name, ts, parent=None, attrs=None, error=None, dur=None):
    return {
        "trace_id": "tr1",
        "span_id": span,
        "parent_span_id": parent,
        "kind": kind,
        "name": name,
        "timestamp": ts,
        "duration_ms": dur,
        "attributes": attrs or {},
        "error": error,
    }


def failing_trace():
    """search(t1) ok -> summarise(t2) ok -> save(t3) fails; t4 depends on t3 and never ran."""
    specs = [
        {"id": "t1", "capability": "web.search", "depends_on": []},
        {"id": "t2", "capability": "llm_reason", "depends_on": ["t1"]},
        {"id": "t3", "capability": "files.write", "depends_on": ["t2"]},
        {"id": "t4", "capability": "chat.reply", "depends_on": ["t3"]},
    ]
    e = [ev("trace.start", "root", "chat", 0, attrs={"goal": "save a summary"})]
    e += [
        ev("span.start", "dag", "dag.execute", 1, "root", {"tasks": specs}),
        ev("span.end", "dag", "dag.execute", 9, "root", {"tasks": specs}, dur=8000),
    ]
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
    e = [
        ev("trace.start", "root", "chat", 0),
        ev(
            "span.start",
            "dag",
            "dag.execute",
            1,
            "root",
            {"tasks": [{"id": "a", "capability": "x", "depends_on": ["ghost"]}]},
        ),
        ev("span.start", "p1", "dag.task:x", 2, "dag", {"task_id": "a"}),
        ev("span.end", "p1", "dag.task:x", 3, "dag", {"task_id": "a"}, error="Timeout", dur=1),
        ev("span.start", "p2", "dag.task:x", 4, "dag", {"task_id": "a"}),
    ]
    g = build_graph(e)
    assert g.node("root").status == NodeStatus.UNFINISHED
    assert g.node("task:a").status == NodeStatus.FAILED and g.node("task:a").attributes["unknown_deps"] == ["ghost"]
    retry = g.node("task:a#2")
    assert retry.status == NodeStatus.UNFINISHED and retry.attributes["attempt"] == 2


def test_orphan_parent_attaches_to_root_and_garbage_is_survivable(tmp_path):
    p = tmp_path / "t.jsonl"
    lines = [
        json.dumps(ev("trace.start", "root", "chat", 0)),
        json.dumps(ev("span.start", "x", "memory.recall", 1, "missing-parent")),
        "{not json",
        "",
    ]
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


def test_task_creation_is_linked_to_the_task_that_runs_it():
    """create_task and submit_task are siblings in the call tree; the runtime task id is what ties them together."""
    e = [
        ev("trace.start", "root", "orchestrator.run", 0),
        ev("span.start", "run", "task_runner.run:x", 1, "root"),
        ev("span.start", "ct", "task_runner.create_task", 2, "run"),
        ev("span.start", "c", "task.create", 2.1, "ct", {"runtime_task_id": "R1", "task_id": "R1"}),
        ev("span.end", "c", "task.create", 2.2, "ct", {"runtime_task_id": "R1"}, dur=100),
        ev("span.end", "ct", "task_runner.create_task", 2.3, "run", dur=300),
        ev("span.start", "st", "task_runner.submit_task", 3, "run"),
        ev("span.start", "s", "task.submit", 3.1, "st", {"runtime_task_id": "R1"}),
        ev("span.start", "x", "task.execute", 3.2, "s", {"runtime_task_id": "R1"}),
        ev("span.end", "x", "task.execute", 3.5, "s", dur=300),
        ev("span.end", "s", "task.submit", 3.6, "st", dur=500),
        ev("span.end", "st", "task_runner.submit_task", 3.7, "run", dur=700),
        ev("span.end", "run", "task_runner.run:x", 4, "root", dur=3000),
        ev("trace.end", "root", "orchestrator.run", 5),
    ]
    from pai.causal import EdgeType, build_graph

    g = build_graph(e)
    assert [(a.id, b.id) for a in g.nodes for b in g.children(a.id, [EdgeType.LIFECYCLE])] == [("c", "s")]
    # an older trace without runtime_task_id: task.* spans carry the runtime id as task_id
    old = [
        dict(x, attributes={"task_id": "R2"} if x["name"] in ("task.create", "task.submit") else x["attributes"])
        for x in e
    ]
    g2 = build_graph(old)
    assert [(a.id, b.id) for a in g2.nodes for b in g2.children(a.id, [EdgeType.LIFECYCLE])] == [("c", "s")]


def test_a_task_that_is_created_but_never_run_has_no_lifecycle_edge():
    from pai.causal import EdgeType, build_graph

    e = [
        ev("trace.start", "root", "run", 0),
        ev("span.start", "c", "task.create", 1, "root", {"runtime_task_id": "R1"}),
        ev("span.end", "c", "task.create", 1.1, "root", dur=100),
        ev("trace.end", "root", "run", 2),
    ]
    assert not [x for x in build_graph(e).edges if x.type == EdgeType.LIFECYCLE]


def side_effect_trace():
    return [
        ev("trace.start", "root", "chat", 0),
        ev("span.start", "pub", "orchestrator.publish_goal", 0.1, "root", {"side_effect": True}),
        ev("span.end", "pub", "orchestrator.publish_goal", 0.2, "root", {"side_effect": True}, dur=100),
        ev("span.start", "work", "orchestrator.plan", 0.3, "root"),
        ev("span.end", "work", "orchestrator.plan", 1, "root", dur=700),
        ev("span.start", "st", "orchestrator.store_interaction", 1.5, "root", {"side_effect": True}),
        ev("span.start", "mem", "memory.add", 1.6, "st"),
        ev("span.end", "mem", "memory.add", 1.7, "st", dur=100),
        ev("span.end", "st", "orchestrator.store_interaction", 1.8, "root", {"side_effect": True}, dur=300),
        ev("trace.end", "root", "chat", 1.2, dur=1200),
        ev("span.start", "old", "legacy.save", 1.9, "root"),
        ev("span.end", "old", "legacy.save", 2.0, "root", dur=100),
    ]


def test_marked_spans_their_children_and_work_after_the_request_ended_are_side_effects():
    g = build_graph(side_effect_trace())
    by = {n: g.node(n).attributes.get("side_effect_by") for n in ("pub", "work", "st", "mem", "old")}
    assert by == {"pub": "marked", "work": None, "st": "marked", "mem": "parent", "old": "after_trace_end"}
    assert not g.node("root").attributes.get("side_effect")


def replan_trace(replacement=("r1_task_1",), failed=("t3",)):
    """The failing trace plus an `orchestrator.replan` span: t3 failed, r1_task_1 replaced it and worked."""
    e = failing_trace()
    e.append(ev("span.start", "rp", "orchestrator.replan", 4.8, "root", {"attempt": 1, "failed_steps": list(failed)}))
    e.append(
        ev(
            "span.end",
            "rp",
            "orchestrator.replan",
            6.0,
            "root",
            {
                "attempt": 1,
                "failed_steps": list(failed),
                "replacement_steps": list(replacement),
                "outcome": "completed",
            },
            dur=1200,
        )
    )
    for sid, tid, ts in (("rs1", "r1_task_1", 5.0),):
        attrs = {"task_id": tid, "capability": "files.write"}
        e.append(ev("span.start", sid, "dag.task:files.write", ts, "rp", attrs))
        e.append(
            ev(
                "span.end",
                sid,
                "dag.task:files.write",
                ts + 1,
                "rp",
                dict(attrs, result={"success": True, "error": None}),
                dur=1000,
            )
        )
    return e


def test_a_replan_links_each_replaced_step_to_what_replaced_it():
    g = build_graph(replan_trace())
    edges = [(x.source, x.target, x.evidence) for x in g.edges if x.type == EdgeType.REPLACED_BY]
    assert edges == [("task:t3", "task:r1_task_1", Evidence.VERIFIED_DEPENDENCY)]
    assert g.node("task:t3").attributes["replaced_by"] == ["r1_task_1"]
    assert g.node("task:r1_task_1").status == NodeStatus.OK


def test_the_replan_edge_makes_the_failed_step_an_ancestor_of_its_replacement():
    g = build_graph(replan_trace())
    assert "task:t3" in [n.id for n in g.ancestors("task:r1_task_1", [EdgeType.REPLACED_BY])]


def test_a_replan_that_names_steps_that_are_not_in_the_trace_adds_no_edge_and_does_not_crash():
    g = build_graph(replan_trace(replacement=("r1_ghost",), failed=("t99",)))
    assert [x for x in g.edges if x.type == EdgeType.REPLACED_BY] == []


def test_a_trace_without_a_replan_has_no_replan_edges():
    assert [x for x in build_graph(failing_trace()).edges if x.type == EdgeType.REPLACED_BY] == []
