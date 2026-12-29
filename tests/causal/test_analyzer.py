"""Root-cause analyzer: one test per rule and per confidence level. Traces are built the way the runtime writes them
(dag.task spans, router.resolve with a `decision`, a state.snapshot span, tool.result errors)."""

from pai.causal import EdgeType, Evidence, build_graph, diagnose
from pai.causal.compare import compare
from pai.causal.patterns import analyze_traces
from pai_causal.analyzer import failure_origins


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


def span(span_id, name, t0, t1, parent, start_attrs=None, end_attrs=None, error=None, dur=1000):
    return [
        ev("span.start", span_id, name, t0, parent, start_attrs),
        ev("span.end", span_id, name, t1, parent, end_attrs or start_attrs, error=error, dur=dur),
    ]


def trace(tasks, *, snapshot=None, extra=(), goal_failed=True):
    """tasks: list of dicts {id, cap, deps, ok, error, dur, device, inputs, attrs, router}"""
    specs = [{"id": t["id"], "capability": t["cap"], "depends_on": t.get("deps", [])} for t in tasks]
    e = [ev("trace.start", "root", "chat", 0, attrs={"goal": "g"})]
    if snapshot is not None:
        e += span("snap", "state.snapshot", 0.5, 0.6, "root", {"snapshot": snapshot})
    e += [
        ev("span.start", "dag", "dag.execute", 1, "root", {"tasks": specs}),
        ev("span.end", "dag", "dag.execute", 90, "root", {"tasks": specs}),
    ]
    for i, t in enumerate(tasks):
        if t.get("never"):
            continue
        sid = f"s_{t['id']}"
        attrs = {"task_id": t["id"], "capability": t["cap"], **t.get("attrs", {})}
        if t.get("inputs"):
            attrs["inputs"] = t["inputs"]
        ok = t.get("ok", True)
        end = dict(attrs, result={"success": ok, "error": None if ok else t.get("error")})
        e += span(sid, f"dag.task:{t['cap']}", 2 + i, 3 + i, "dag", attrs, end, dur=t.get("dur", 1000))
        if t.get("device"):
            e += span(f"sel_{t['id']}", "task_runner.select_device", 2.1 + i, 2.2 + i, sid, {"device_id": t["device"]})
        if t.get("router"):
            e += span(f"r_{t['id']}", "router.resolve", 2.1 + i, 2.2 + i, sid, {"capability": t["cap"]}, t["router"])
        if not ok and t.get("error"):
            e.append(
                ev("tool.result", sid, f"tool:{t['cap']}", 3 + i, None, {"capability": t["cap"]}, error=t["error"])
            )
    e += list(extra)
    e.append(
        ev(
            "trace.end",
            "root",
            "chat",
            99,
            attrs={"status": "failed" if goal_failed else "ok"},
            error="TaskFailed" if goal_failed else None,
        )
    )
    return e


def dx(tasks, failure_id=None, **kw):
    g = build_graph(trace(tasks, **kw))
    return g, diagnose(g, failure_id)


# ---------------------------------------------------------------- rules


def test_permission_blocked_device_is_read_from_the_router_record():
    _g, d = dx(
        [
            {
                "id": "t1",
                "cap": "camera.capture",
                "ok": False,
                "error": "no target",
                "router": {
                    "candidate_count": 0,
                    "decision": {
                        "candidates": [],
                        "rejected": [
                            {
                                "device": "phone",
                                "plugin": "camera",
                                "reason": "permission not allowed on the device: camera",
                            }
                        ],
                    },
                },
            }
        ]
    )
    assert d.root_cause.code == "permission_needed" and d.root_cause.rule == "router_rejection"
    assert d.confidence == "high" and not d.unknown
    assert "phone" in d.evidence[0] and d.root_cause.hint


def test_plugin_not_installed_and_incompatible_and_no_candidates():
    for reason, code in [
        ("not installed/enabled on device", "plugin_not_installed"),
        ("1.0.0: requires app >= 2", "incompatible_version"),
    ]:
        _, d = dx(
            [
                {
                    "id": "t1",
                    "cap": "x.y",
                    "ok": False,
                    "error": "e",
                    "router": {
                        "candidate_count": 0,
                        "decision": {"candidates": [], "rejected": [{"device": "d", "plugin": "p", "reason": reason}]},
                    },
                }
            ]
        )
        assert d.root_cause.code == code
    _, d = dx(
        [
            {
                "id": "t1",
                "cap": "x.y",
                "ok": False,
                "error": "e",
                "router": {"candidate_count": 0, "decision": {"candidates": [], "rejected": []}},
            }
        ]
    )
    assert d.root_cause.code == "no_capability"


def test_a_router_that_found_candidates_is_not_blamed():
    _, d = dx(
        [
            {
                "id": "t1",
                "cap": "x.y",
                "ok": False,
                "error": "boom",
                "router": {"candidate_count": 1, "decision": {"candidates": [{"device_id": "d"}], "rejected": []}},
            }
        ]
    )
    assert d.unknown and d.root_cause is None and d.confidence == "unknown"
    assert d.evidence == ["task:t1 failed with: boom"]


def test_error_text_rules_timeout_offline_space_access_declined():
    cases = {
        "Device d did not respond in 30s": "device_timeout",
        "device d is not connected": "device_offline",
        "No space left on device": "no_space",
        "EACCES: permission denied": "file_access_denied",
        "declined by the user": "declined",
    }
    for text, code in cases.items():
        _, d = dx([{"id": "t1", "cap": "files.write", "ok": False, "error": text}])
        assert d.root_cause.code == code, text
        assert d.root_cause.strength == "verified" and d.confidence == "high"


def test_offline_device_in_the_snapshot_is_circumstantial_so_medium():
    snap = {
        "source_device_id": "phone",
        "devices": [{"id": "laptop", "name": "Laptop", "status": "offline", "allow_remote_invoke": True}],
    }
    _, d = dx([{"id": "t1", "cap": "files.read", "ok": False, "error": "boom", "device": "laptop"}], snapshot=snap)
    assert d.root_cause.code == "device_offline" and d.root_cause.strength == "circumstantial"
    assert d.confidence == "medium" and "offline at planning time" in d.evidence[0]


def test_remote_use_switch_off_in_the_snapshot():
    snap = {
        "source_device_id": "phone",
        "devices": [{"id": "laptop", "name": "Laptop", "status": "online", "allow_remote_invoke": False}],
    }
    _, d = dx([{"id": "t1", "cap": "files.read", "ok": False, "error": "not found", "device": "laptop"}], snapshot=snap)
    assert d.root_cause.code == "remote_access_off"
    snap["source_device_id"] = "laptop"  # the request came from the device itself: the switch is irrelevant
    _, d = dx([{"id": "t1", "cap": "files.read", "ok": False, "error": "not found", "device": "laptop"}], snapshot=snap)
    assert d.unknown


def test_a_recorded_error_beats_a_circumstantial_state():
    snap = {"devices": [{"id": "laptop", "name": "L", "status": "offline"}]}
    _, d = dx(
        [
            {
                "id": "t1",
                "cap": "files.read",
                "ok": False,
                "error": "Device laptop did not respond in 30s",
                "device": "laptop",
            }
        ],
        snapshot=snap,
    )
    assert d.root_cause.code == "device_timeout" and d.root_cause.strength == "verified"
    assert [a.code for a in d.alternatives] == ["device_offline"]


def test_retry_exhaustion_is_added_to_the_evidence():
    tasks = [{"id": "t1", "cap": "files.write", "ok": False, "error": "Device d did not respond in 30s"}]
    e = trace(tasks)
    e += span(
        "s_t1b",
        "dag.task:files.write",
        4,
        5,
        "dag",
        {"task_id": "t1", "capability": "files.write"},
        {
            "task_id": "t1",
            "capability": "files.write",
            "result": {"success": False, "error": "Device d did not respond in 30s"},
        },
    )
    g = build_graph(e)
    d = diagnose(g, "task:t1#2")
    assert any("tried 2 times" in line for line in d.evidence)


def test_reference_error_is_the_cause():
    _, d = dx(
        [
            {"id": "t1", "cap": "web.search"},
            {
                "id": "t2",
                "cap": "files.write",
                "deps": ["t1"],
                "ok": False,
                "error": "reference_unresolved: path",
                "attrs": {"reference_error": "reference_unresolved"},
            },
        ],
        failure_id="task:t2",
    )
    assert d.root_cause.code == "reference_failed" and d.confidence == "high"


# ---------------------------------------------------------------- upstream and ranking


def test_the_earliest_failed_ancestor_is_the_root_cause_and_victims_are_not_origins():
    tasks = [
        {"id": "t1", "cap": "camera.capture", "ok": False, "error": "device d is not connected"},
        {"id": "t2", "cap": "files.stat", "deps": ["t1"], "ok": False, "error": "no path"},
        {"id": "t3", "cap": "chat.reply", "deps": ["t2"], "never": True},
    ]
    g = build_graph(trace(tasks))
    assert [n.id for n in failure_origins(g)] == ["task:t1"]
    d = diagnose(g)
    assert d.failure_id == "task:t1" and d.root_cause.code == "device_offline"
    d2 = diagnose(g, "task:t3")  # a skipped step is explained by what it waited for
    assert d2.failure_id == "task:t1" and d2.root_cause.code == "device_offline" and "was skipped" in d2.summary
    d3 = diagnose(g, "task:t2")  # the chain: the earliest explains the later
    assert d3.root_cause.node_id == "task:t1" and d3.confidence == "high"


def test_an_instant_upstream_step_is_circumstantial_and_data_lineage_counts():
    tasks = [
        {"id": "t1", "cap": "camera.capture", "dur": 2, "attrs": {"device_id": "phone"}},
        {
            "id": "t2",
            "cap": "files.stat",
            "ok": False,
            "error": "no such file",
            "inputs": [{"param": "path", "from_task": "t1"}],
            "deps": ["t1"],
        },
    ]
    g, d = dx(tasks)
    assert any(e.type == EdgeType.CONSUMED and e.source == "task:t1" for e in g.edges)
    assert d.root_cause.code == "nothing_ran" and d.root_cause.strength == "circumstantial"
    # builtin / conversational steps are exempt, and a normal duration is not suspicious
    for t1 in (
        {"id": "t1", "cap": "chat.reply", "dur": 2},
        {"id": "t1", "cap": "camera.capture", "dur": 900, "attrs": {"device_id": "phone"}},
    ):
        _, d = dx([t1, tasks[1]])
        assert d.unknown


def test_competing_verified_causes_on_separate_branches_are_medium():
    tasks = [
        {"id": "a", "cap": "x.a", "ok": False, "error": "device d is not connected"},
        {"id": "b", "cap": "x.b", "ok": False, "error": "No space left on device"},
        {"id": "c", "cap": "x.c", "deps": ["a", "b"], "ok": False, "error": "needs both"},
    ]
    _, d = dx(tasks, "task:c")
    assert d.confidence == "medium" and {d.root_cause.code} | {a.code for a in d.alternatives} == {
        "device_offline",
        "no_space",
    }


def test_only_temporal_evidence_is_low_and_never_the_root_cause():
    tasks = [
        {"id": "a", "cap": "x.a", "ok": False, "error": "device d is not connected"},
        {"id": "b", "cap": "x.b", "ok": False, "error": "weird"},
    ]  # no edge between them
    g = build_graph(trace(tasks))
    d = diagnose(g, "task:b")
    assert d.root_cause is None and d.confidence == "low" and not d.unknown
    assert d.alternatives[0].strength == "temporal" and d.alternatives[0].code == "device_offline"
    assert sorted(n.id for n in failure_origins(g)) == ["task:a", "task:b"]


def test_a_stopped_step_is_explained_also_from_a_trace_without_the_reason():
    """Traces written before the reason was recorded still have the confirmation span (ISS-0457)."""
    step = [{"id": "t1", "cap": "camera.capture", "ok": False, "error": "Task cancelled"}]
    asked = span("c1", "task.confirm", 2.1, 2.9, "s_t1", {"task_id": "r1"}, {"outcome": "cancelled"}, dur=345000)
    _, d = dx(step, extra=asked)
    assert d.root_cause.code == "stopped_at_approval" and d.confidence == "high"
    assert any("after 345 s" in e for e in d.evidence)

    approved = span("c1", "task.confirm", 2.1, 2.2, "s_t1", {"task_id": "r1"}, {"outcome": "approved"})
    _, d = dx(step, extra=approved)
    assert d.root_cause.code == "stopped"  # approved, then stopped while it ran


def test_nothing_in_the_evidence_is_unknown_and_nothing_failed_is_said_plainly():
    _, d = dx([{"id": "t1", "cap": "x.y", "ok": False, "error": "something odd"}])
    assert d.unknown and d.root_cause is None and d.confidence == "unknown" and d.evidence
    g = build_graph(trace([{"id": "t1", "cap": "x.y"}], goal_failed=False))
    assert diagnose(g).summary == "Nothing failed in this request."
    assert diagnose(g, "nope").unknown and diagnose(g, "task:t1").summary.endswith("did not fail.")


def test_annotate_adds_a_hypothesis_edge_and_nothing_else_changes():
    tasks = [
        {"id": "t1", "cap": "camera.capture", "ok": False, "error": "device d is not connected"},
        {"id": "t2", "cap": "files.stat", "deps": ["t1"], "ok": False, "error": "no path"},
    ]
    g = build_graph(trace(tasks))
    before = len(g.edges)
    d = diagnose(g, "task:t2", annotate=True)
    added = [e for e in g.edges if e.type == EdgeType.FAILED_BECAUSE]
    assert len(g.edges) == before + 1 and added[0].evidence == Evidence.HYPOTHESIS
    assert (added[0].source, added[0].target) == ("task:t1", "task:t2") and d.root_cause.node_id == "task:t1"
    assert diagnose(build_graph(trace(tasks)), "task:t2").to_dict()["root_cause"]["code"] == "device_offline"


# ---------------------------------------------------------------- compare and patterns


def _router(cands, rejected=()):
    return {
        "candidate_count": len(cands),
        "capability": "camera.capture",
        "decision": {"candidates": cands, "rejected": list(rejected)},
    }


def test_compare_lists_what_changed_between_the_last_success_and_the_failure():
    good_snap = {
        "runtime_version": "1.0",
        "prompts": {"planning.goal_decomposition": "v1.2.0"},
        "devices": [{"id": "d", "name": "Phone", "status": "online", "allow_remote_invoke": True}],
    }
    bad_snap = {
        "runtime_version": "1.0",
        "prompts": {"planning.goal_decomposition": "v1.2.1"},
        "devices": [{"id": "d", "name": "Phone", "status": "offline", "allow_remote_invoke": False}],
    }
    good = build_graph(
        trace(
            [{"id": "t1", "cap": "camera.capture", "router": _router([{"device_id": "d", "plugin_id": "camera"}])}],
            snapshot=good_snap,
            goal_failed=False,
        )
    )
    bad = build_graph(
        trace(
            [
                {
                    "id": "t1",
                    "cap": "camera.capture",
                    "ok": False,
                    "error": "x",
                    "router": _router(
                        [], [{"device": "d", "plugin": "camera", "reason": "not installed/enabled on device"}]
                    ),
                }
            ],
            snapshot=bad_snap,
        )
    )
    changes = compare(good, bad)
    by_area = {(c.area, c.subject): c for c in changes}
    assert by_area[("prompt", "planning.goal_decomposition")].after == "v1.2.1"
    assert by_area[("state", "device Phone: status")].before == "online"
    assert by_area[("state", "device Phone: allow_remote_invoke")].after is False
    assert ("routing", "camera.capture: offered") in by_area and ("routing", "camera.capture: left out") in by_area
    assert by_area[("task", "t1 (camera.capture)")].after == "failed"
    assert compare(good, good) == []


def test_patterns_find_the_cause_that_repeats_and_the_rates():
    def failing(device):
        return trace(
            [
                {
                    "id": "t1",
                    "cap": "files.read",
                    "ok": False,
                    "error": "Device d did not respond in 30s",
                    "device": device,
                    "router": _router([{"device_id": device, "plugin_id": "files", "plugin_version": "1.0.1"}]),
                }
            ]
        )

    ok = trace(
        [
            {
                "id": "t1",
                "cap": "files.read",
                "device": "laptop",
                "router": _router([{"device_id": "laptop", "plugin_id": "files", "plugin_version": "1.0.1"}]),
            }
        ],
        goal_failed=False,
    )
    graphs = [build_graph(failing("laptop")) for _ in range(3)] + [
        build_graph(ok),
        build_graph(trace([{"id": "t1", "cap": "x.y", "ok": False, "error": "odd"}])),
    ]
    r = analyze_traces(graphs)
    assert (r.requests, r.failed_requests, r.unexplained) == (5, 4, 1)
    assert [(x.code, x.count, x.devices, x.capabilities) for x in r.repeated] == [
        ("device_timeout", 3, {"laptop": 3}, {"files.read": 3})
    ]
    assert r.rate_by_capability["files.read"] == {"runs": 4, "failures": 3, "rate": 0.75}
    assert r.rate_by_device["laptop"]["failures"] == 3 and r.rate_by_plugin_version["files@1.0.1"]["runs"] == 4
    assert analyze_traces(graphs, min_repeat=4).repeated == []
