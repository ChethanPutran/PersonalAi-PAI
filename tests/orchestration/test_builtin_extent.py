"""Every built-in that returns a list or a text says whether that is everything (PAI-ORCH-047, step 4).

A list that ends early and does not say so gives an answer that is wrong and looks right ("You have 20 notes"). So the
declared result has ``truncated`` (and ``total`` when the tool can count), or ``builtin_extent.json`` says why nothing is
ever left out. Device plugins are held to the same by ``plugin_registry/tests/registry/test_registry_extent.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pai.common.extent import TOTAL, TRUNCATED
from pai.notes.handlers import build_notes_capabilities
from pai.notes.store import FileNoteStore
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.orchestration.builtin_plugins import BuiltinPluginSet
from pai.orchestration.builtins.tasks import build_task_capabilities
from pai.tasks.models import TaskStatus
from pai.transfer.handlers import build_transfer_capabilities
from pai.watch.handlers import build_watch_capabilities

LISTED = json.loads(Path(__file__).with_name("builtin_extent.json").read_text(encoding="utf-8"))
ALWAYS_WHOLE: dict[str, str] = LISTED["always_whole"]
#: Fields that hold the text a tool was asked for.
TEXTS = frozenset({"text", "content", "answer", "markdown"})
#: With one of these a tool can leave something out.
LIMITS = frozenset({"limit", "max_results", "max_items", "max_chars", "max_rows"})


class _Anything(dict[str, Any]):
    """Every dependency a family may ask for."""

    def __missing__(self, _name: str) -> Any:
        return MagicMock()

    def __contains__(self, _name: object) -> bool:
        return True

    def get(self, name: str, default: Any = None) -> Any:
        return None if name == "ocr" else MagicMock()


BUILT: dict[str, BuiltinCapability] = {
    cap.id: cap for caps in BuiltinPluginSet(ALL_BUILTIN_PLUGINS).build(_Anything()).values() for cap in caps
}


def returns_many(output: dict[str, Any] | None) -> bool:
    """Whether a result is a list of things, or the text that was asked for. Labels of one thing are neither."""
    properties = (output or {}).get("properties") or {}
    lists = [spec for spec in properties.values() if spec.get("type") == "array"]
    return bool(TEXTS & properties.keys()) or any((spec.get("items") or {}).get("type") != "string" for spec in lists)


SILENT = sorted(
    cid for cid, cap in BUILT.items() if returns_many(cap.output) and TRUNCATED not in cap.output["properties"]
)


def test_a_tool_that_returns_many_says_whether_it_is_all() -> None:
    assert len(BUILT) > 80 and "todo.list" in BUILT
    new = set(SILENT) - ALWAYS_WHOLE.keys() - set(LISTED["known_gaps"])
    assert not new, (
        f"declare `truncated` (pai.common.extent: COUNTED or MAY_BE_PART) for {sorted(new)}, or say in "
        "builtin_extent.json why the result is always everything"
    )


def test_the_lists_hold_only_what_is_needed() -> None:
    assert not (set(LISTED["known_gaps"]) | ALWAYS_WHOLE.keys()) - set(SILENT), "remove what is fixed or gone"
    assert list(ALWAYS_WHOLE) == sorted(ALWAYS_WHOLE) and LISTED["known_gaps"] == sorted(LISTED["known_gaps"])


@pytest.mark.parametrize("capability", sorted(ALWAYS_WHOLE))
def test_what_is_always_whole_takes_no_limit(capability: str) -> None:
    assert len(ALWAYS_WHOLE[capability]) > 20
    assert not LIMITS & (BUILT[capability].parameters.get("properties") or {}).keys()


def _one(capabilities: list[BuiltinCapability], wanted: str) -> Any:
    return next(cap.handler for cap in capabilities if cap.id == wanted)


async def test_notes_say_how_many_there_are(tmp_path: Path) -> None:
    store = FileNoteStore(str(tmp_path), max_notes=500, max_chars=100)
    for number in range(23):
        await store.create("ana", f"Note {number}", "tea", [])
    notes = build_notes_capabilities(store)
    listed = await _one(notes, "notes.list")({}, user_id="ana")
    assert (len(listed["notes"]), listed[TOTAL], listed[TRUNCATED]) == (20, 23, True)
    assert list(listed)[:2] == [TOTAL, TRUNCATED], "first, so they survive when a reader shortens the result"
    found = await _one(notes, "notes.search")({"query": "tea", "limit": 200}, user_id="ana")
    assert (len(found["results"]), found[TOTAL], found[TRUNCATED]) == (23, 23, False)
    assert (await _one(notes, "notes.list")({}, user_id="ben")) == {"notes": [], TOTAL: 0, TRUNCATED: False}


async def test_tasks_say_how_many_there_are() -> None:
    made = MagicMock(isoformat=lambda: "2027-01-02T00:00:00")
    task = SimpleNamespace(id="t", name="n", status=TaskStatus.COMPLETED, capability="x", created_at=made)
    manager = SimpleNamespace(list=AsyncMock(return_value=[task] * 60))
    listing = _one(build_task_capabilities(manager), "task.list")
    first = await listing({}, user_id="ana")
    assert (len(first["tasks"]), first[TOTAL], first[TRUNCATED]) == (50, 60, True)
    assert (await listing({"limit": 999}, user_id="ana"))[TRUNCATED] is False


async def test_transfers_and_watches_say_how_many_there_are() -> None:
    rows = [{"id": str(n), "summary": "done"} for n in range(7)]
    sent = await _one(build_transfer_capabilities(SimpleNamespace(list=lambda _user: rows)), "transfer.status")(
        {}, user_id="ana"
    )
    assert (len(sent["transfers"]), sent[TOTAL], sent[TRUNCATED]) == (5, 7, True)
    service = SimpleNamespace(list=lambda _user, active_only=False: [] if active_only else rows)
    watched = await _one(build_watch_capabilities(service), "watch.status")({}, user_id="ana")
    assert (len(watched["watches"]), watched[TOTAL], watched[TRUNCATED]) == (3, 7, True)
