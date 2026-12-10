"""Mechanical part of src/pai/observability/TRACING.md: span names, and a ratchet on legacy attribute keys."""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pai"
NAME = re.compile(r"""\.span\(\s*f?"([^"]+)\"""")
SITE = re.compile(r"""\.span\(\s*f?"[^"]+"\s*,(.*?)\)\s*as\s""", re.S)
VALID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+(:.+)?$")

# Legacy keyword attributes: the number of span sites using them may go down, never up (see "Known deviations").
LEGACY_MAX = {"plugin": 7, "executor": 1, "preferred_device": 3}


def _sources():
    return [p for p in SRC.rglob("*.py")]


def test_span_names_are_component_dot_operation():
    bad = []
    for p in _sources():
        for m in NAME.finditer(p.read_text(encoding="utf-8")):
            name = m.group(1).replace("{", "x").replace("}", "y")       # f-string placeholders
            if not VALID.match(name):
                bad.append(f"{p.relative_to(SRC)}: {m.group(1)}")
    assert not bad, "span names must be '<component>.<operation>[:<capability>]' (src/pai/observability/TRACING.md):\n" + "\n".join(bad)


def test_legacy_attribute_keys_do_not_spread():
    counts = {k: 0 for k in LEGACY_MAX}
    for p in _sources():
        for m in SITE.finditer(p.read_text(encoding="utf-8")):
            for key in re.findall(r"(?m)^\s*([a-z_][a-z0-9_]*)=", m.group(1)):
                if key in counts:
                    counts[key] += 1
    over = {k: (counts[k], LEGACY_MAX[k]) for k in counts if counts[k] > LEGACY_MAX[k]}
    assert not over, f"use the canonical key from TRACING.md (plugin_id, executor_id, preferred_device_id); (now, allowed): {over}"


def test_the_convention_page_exists_and_names_the_dependent_spans():
    text = (SRC / "observability" / "TRACING.md").read_text(encoding="utf-8")
    for name in ("dag.execute", "router.resolve", "task.create", "capability_selector.select", "runtime_task_id"):
        assert name in text
