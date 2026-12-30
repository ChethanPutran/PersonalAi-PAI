"""LLM capability selector: family stage, capability stage, and every way it must fall back to the full list."""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pai.integrations.catalog import load_connectors
from pai.integrations.wiring import register_connector
from pai.orchestration.builtin_metadata import family_summary
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.planning.llm_capability_select import (
    FAILED_REASONS,
    MAX_BLURB,
    LLMCapabilitySelector,
    describe_family,
    group_by_family,
    parse_names,
)

CONNECTORS = Path(__file__).parents[2] / "connectors"

P = {"type": "object", "properties": {}}


def cap(desc):
    return {"description": desc, "parameters": P}


CAPS = {
    "chat.reply": cap("Reply"),
    "schedule.create": cap("Schedule"),
    "task.list": cap("Tasks"),
    "shell.exec": cap("Shell"),
    "research.search_papers": cap("Find academic papers on a topic"),
    "research.search_scholar": cap("Scholar search"),
    "camera.capture": cap("Take a photo"),
    "camera.record": cap("Record video"),
    "browser.navigate": cap("Open a web page"),
    "audio.volume": cap("Set the volume"),
    "contacts.search": cap("Find a contact"),
    "clipboard.read": cap("Read the clipboard"),
    "location.get": cap("Where the device is"),
    "flashlight.set": cap("Flashlight"),
}
CAPS.update({f"files.op{i}": cap(f"file operation {i}") for i in range(8)})  # a large family (> 6)


class FakeLLM:
    def __init__(self, *answers, error=None, delay=0.0):
        self.answers, self.error, self.delay, self.prompts = list(answers), error, delay, []

    async def generate_request(self, request, route=None):
        self.prompts.append(request.messages[0].content)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.answers.pop(0))


def run(llm, goal="Give me atleast 5 papers", caps=CAPS, **kw):
    return asyncio.run(LLMCapabilitySelector(llm, timeout_seconds=0.2).select(goal, caps, **kw))


def test_family_stage_picks_research_and_keeps_always_offered():
    llm = FakeLLM('["research"]')
    sel = run(llm)
    assert sel.confident and sel.reason == "llm:research"
    assert {"research.search_papers", "research.search_scholar", "chat.reply"} <= set(sel.ids)
    assert not any(i.startswith(("camera.", "files.", "shell.", "schedule.")) for i in sel.ids)
    assert len(llm.prompts) == 1 and "research" in llm.prompts[0] and "camera" in llm.prompts[0]


def test_large_family_goes_to_the_second_stage_small_family_does_not():
    llm = FakeLLM('["files","camera"]', '["files.op1","files.op3"]')
    sel = run(llm, "take a photo and save it")
    assert len(llm.prompts) == 2  # only `files` is large
    assert "files.op1" in sel.ids and "files.op3" in sel.ids and "files.op5" not in sel.ids
    assert "camera.capture" in sel.ids and "camera.record" in sel.ids


def test_unknown_names_are_dropped_and_prompt_injection_in_answer_adds_nothing():
    assert parse_names('Sure! ["files", "rm -rf", "FILES", "camera"]', ["files", "camera"]) == ["files", "camera"]
    assert parse_names('<think>x [1]</think>["camera"]', ["camera"]) == ["camera"]
    assert parse_names("no json here", ["camera"]) == []


@pytest.mark.parametrize(
    "llm",
    [
        FakeLLM(error=RuntimeError("boom")),
        FakeLLM('["research"]', delay=1.0),  # timeout
        FakeLLM("I do not know"),  # unparsable
        FakeLLM("[]"),  # nothing chosen
        FakeLLM('["nonexistent"]'),  # only unknown names
    ],
)
def test_every_failure_is_reported_so_the_caller_can_fall_back(llm):
    sel = run(llm)
    assert not sel.confident and sel.ids == sorted(CAPS) and sel.reason in FAILED_REASONS


def test_the_time_limit_covers_both_rounds_and_keeps_the_families_already_chosen():
    llm = FakeLLM('["files"]', '["files.op1"]', delay=0.15)  # each call fits in 0.2 s, both together do not
    sel = run(llm, "organise my files")
    assert len(llm.prompts) == 2 and sel.confident and sel.reason == "llm:files"
    assert all(f"files.op{i}" in sel.ids for i in range(8)) and "camera.capture" not in sel.ids


def test_empty_second_stage_answer_keeps_that_family_whole():
    sel = run(FakeLLM('["files"]', "[]"), "organise my files")
    assert all(f"files.op{i}" in sel.ids for i in range(8))


def test_one_call_covers_every_large_family():
    caps = {**CAPS, **{f"notes.op{i}": cap(f"note operation {i}") for i in range(8)}}
    llm = FakeLLM('["files","notes","camera"]', '["files.op1","notes.op2"]')
    sel = run(llm, "copy my photos into a note", caps)
    assert len(llm.prompts) == 2 and "files.op7" in llm.prompts[1] and "notes.op7" in llm.prompts[1]
    assert {"files.op1", "notes.op2", "camera.capture"} <= set(sel.ids)
    assert not {"files.op5", "notes.op5"} & set(sel.ids)


def test_a_chosen_family_without_a_pick_keeps_its_everyday_tools():
    """Trace idem_a1267a85: the model chose `files`, then picked nothing in it, and all 15 tools were shown."""
    real = ("list", "read", "write", "copy", "move", "delete", "du", "hash")
    caps = {**{c: e for c, e in CAPS.items() if not c.startswith("files.")}, **{f"files.{n}": cap(n) for n in real}}
    sel = run(FakeLLM('["files"]', "[]"), "compare it with the version in my folder", caps)
    assert {c for c in sel.ids if c.startswith("files.")} == {"files.list", "files.read", "files.write"}


def test_sticky_capabilities_and_previous_families_are_used():
    llm = FakeLLM('["camera"]')
    sel = run(llm, "do that again", sticky=["research.search_papers"], history="user: papers on VLA")
    assert "research.search_papers" in sel.ids
    assert "Families used by the previous request: research" in llm.prompts[0] and "papers on VLA" in llm.prompts[0]


def test_few_capabilities_or_no_llm_skip_selection():
    small = {k: CAPS[k] for k in list(CAPS)[:5]}
    assert not asyncio.run(LLMCapabilitySelector(FakeLLM()).select("x y", small)).confident
    assert not asyncio.run(LLMCapabilitySelector(None).select("x y", CAPS)).confident


def test_group_by_family():
    assert group_by_family(["a.x", "a.y", "b.z"]) == {"a": ["a.x", "a.y"], "b": ["b.z"]}


def test_a_family_is_described_as_a_whole_not_by_its_first_tool_ISS_0452():
    llm = FakeLLM('["transfer"]')
    caps = {
        **CAPS,
        "transfer.cancel": cap("Cancel one of the user's file transfers that is still in progress"),
        "transfer.send": cap("Send a file from one device to another"),
    }
    run(llm, "send this file to my laptop", caps=caps)
    line = next(row for row in llm.prompts[0].splitlines() if row.startswith("- transfer"))
    assert line.startswith("- transfer (2): Send files between the user's devices")


def test_a_family_without_a_summary_lists_its_tools():
    assert describe_family("gadget", ["gadget.start", "gadget.stop"]) == "tools: start, stop"


def test_a_long_family_line_is_cut_between_words():
    line = describe_family("gadget", [f"gadget.operation_{i}" for i in range(40)])
    assert len(line) <= MAX_BLURB + len(" ...") and re.search(r"operation_\d+ \.\.\.$", line)


def test_every_builtin_family_says_what_it_is_for():
    families = {
        prefix.split(".", 1)[0]
        for plugin in ALL_BUILTIN_PLUGINS
        if plugin.id != "admin_test"  # offered to admins only, for testing
        for prefix in (plugin.prefixes or (f"{plugin.id}.",))
    }
    assert {f for f in families if not 20 <= len(family_summary(f)) <= MAX_BLURB} == set()


def test_a_connected_service_is_described_by_its_connector_file():
    spec = load_connectors(CONNECTORS)["github"]
    register_connector(spec, MagicMock())
    assert describe_family("github", ["github.get_me"]).startswith("GitHub: Read your repositories, issues")
