"""``undoHint``: when a step fails, the user is told how to undo the earlier steps that already ran."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from pai.orchestration.failure_report import add_undo_hints
from pai.plugins.manifest_models import CapabilitySpec


def plugins(hints):
    """A plugin manager that knows `hints` {capability: undoHint or None}."""
    caps = {c: SimpleNamespace(undoHint=h) for c, h in hints.items()}
    return SimpleNamespace(
        get_plugin_for_capability=lambda c: SimpleNamespace(id="p") if c in caps else None,
        get_manifest=lambda pid: SimpleNamespace(get_capability=lambda c: caps.get(c)),
    )


def results():
    return [
        {"task_id": "a", "capability": "files.write", "success": True, "status": "completed"},
        {"task_id": "b", "capability": "net.send", "success": False, "status": "failed", "hint": "Try later."},
    ]


def test_hint_of_a_completed_step_is_added_when_a_later_step_failed():
    rs = results()
    out = add_undo_hints(rs, plugins({"files.write": "Delete the file it created.", "net.send": "x"}))
    assert out == [{"task_id": "a", "capability": "files.write", "undo": "Delete the file it created."}]
    assert rs[1]["hint"].startswith("Try later. Steps that already ran were not undone: files.write: Delete")


def test_nothing_failed_or_nothing_declared_adds_nothing():
    ok = [dict(results()[0])]
    assert add_undo_hints(ok, plugins({"files.write": "Delete it."})) == []
    rs = results()
    assert add_undo_hints(rs, plugins({"files.write": None})) == [] and rs[1]["hint"] == "Try later."


def test_a_failing_lookup_never_breaks_the_reply():
    pm = plugins({})
    pm.get_plugin_for_capability = lambda c: 1 / 0
    assert add_undo_hints(results(), pm) == []


def test_manifest_field_is_bounded():
    base = {"id": "x.y", "description": "d"}
    assert CapabilitySpec(**base, undoHint="Delete it.").undoHint == "Delete it."
    with pytest.raises(ValidationError):
        CapabilitySpec(**base, undoHint="x" * 301)
    with pytest.raises(ValidationError):
        CapabilitySpec(**base, undoHint="")
