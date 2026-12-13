"""Mechanical part of src/pai/observability/TRACING.md: span names and the canonical attribute keys."""

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pai"
VALID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+(:.+)?$")

# legacy span attribute -> the canonical key (TRACING.md section 2). No span may use the legacy one any more.
LEGACY = {
    "plugin": "plugin_id",
    "executor": "executor_id",
    "preferred_device": "preferred_device_id",
    "chosen_device": "chosen",
}


def _span_calls():
    """Yield (relative path, line, span name or None, keyword names, call node) for every `<x>.span("name", ...)` call."""
    for p in SRC.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "span"
                and node.args
            ):
                first = node.args[0]
                name = (
                    first.value
                    if isinstance(first, ast.Constant) and isinstance(first.value, str)
                    else (
                        "".join(v.value if isinstance(v, ast.Constant) else "x" for v in first.values)
                        if isinstance(first, ast.JoinedStr)
                        else None
                    )
                )
                if name is not None:
                    yield p.relative_to(SRC), node.lineno, name, [k.arg for k in node.keywords if k.arg], node


def _set_attribute_keys():
    for p in SRC.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "set_attribute"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                yield p.relative_to(SRC), node.lineno, node.args[0].value


def test_span_names_are_component_dot_operation():
    bad = [f"{p}:{line}: {name}" for p, line, name, _, _ in _span_calls() if not VALID.match(name)]
    assert not bad, (
        "span names must be '<component>.<operation>[:<capability>]' (src/pai/observability/TRACING.md):\n"
        + "\n".join(bad)
    )


def test_spans_use_the_canonical_attribute_keys():
    bad = [
        f"{p}:{line}: {name} uses {k!r}, use {LEGACY[k]!r}"
        for p, line, name, kws, _ in _span_calls()
        for k in kws
        if k in LEGACY
    ]
    bad += [
        f"{p}:{line}: set_attribute({k!r}), use {LEGACY[k]!r}" for p, line, k in _set_attribute_keys() if k in LEGACY
    ]
    assert not bad, "see 'Attribute keys' in src/pai/observability/TRACING.md:\n" + "\n".join(bad)


def test_the_convention_page_exists_and_names_the_dependent_spans():
    text = (SRC / "observability" / "TRACING.md").read_text(encoding="utf-8")
    for name in ("dag.execute", "router.resolve", "task.create", "capability_selector.select", "runtime_task_id"):
        assert name in text


SIDE_EFFECT_SPANS = {
    "orchestrator.publish_goal",
    "orchestrator.publish_plan_created",
    "orchestrator.persist_interaction",
    "orchestrator.store_interaction",
    "memory.remember_interaction",
    "procedural.add_workflow",
}


def test_side_effect_spans_say_so():
    """The graph dims these and keeps them out of the time layers; it only knows because the span carries `side_effect=True`."""
    seen = {name for _, _, name, kws, _ in _span_calls() if name in SIDE_EFFECT_SPANS and "side_effect" in kws}
    assert seen == SIDE_EFFECT_SPANS, f"missing side_effect=True on: {sorted(SIDE_EFFECT_SPANS - seen)}"
