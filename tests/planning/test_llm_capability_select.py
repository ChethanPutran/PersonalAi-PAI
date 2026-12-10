"""LLM capability selector: family stage, capability stage, and every way it must fall back to the full list."""
import asyncio
from types import SimpleNamespace

import pytest

from pai.planning.llm_capability_select import LLMCapabilitySelector, group_by_family, parse_names

P = {"type": "object", "properties": {}}


def cap(desc):
    return {"description": desc, "parameters": P}


CAPS = {
    "chat.reply": cap("Reply"), "schedule.create": cap("Schedule"), "task.list": cap("Tasks"), "shell.exec": cap("Shell"),
    "research.search_papers": cap("Find academic papers on a topic"), "research.search_scholar": cap("Scholar search"),
    "camera.capture": cap("Take a photo"), "camera.record": cap("Record video"),
    "browser.navigate": cap("Open a web page"), "audio.volume": cap("Set the volume"),
    "contacts.search": cap("Find a contact"), "clipboard.read": cap("Read the clipboard"),
    "location.get": cap("Where the device is"), "flashlight.set": cap("Flashlight"),
}
CAPS.update({f"files.op{i}": cap(f"file operation {i}") for i in range(8)})   # a large family (> 6)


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


def run(llm, goal="Give me atleast 5 papers", **kw):
    return asyncio.run(LLMCapabilitySelector(llm, timeout_seconds=0.2).select(goal, CAPS, **kw))


def test_family_stage_picks_research_and_keeps_always_offered():
    llm = FakeLLM('["research"]')
    sel = run(llm)
    assert sel.confident and sel.reason == "llm:research"
    assert {"research.search_papers", "research.search_scholar", "chat.reply", "shell.exec"} <= set(sel.ids)
    assert not any(i.startswith(("camera.", "files.")) for i in sel.ids)
    assert len(llm.prompts) == 1 and "research" in llm.prompts[0] and "camera" in llm.prompts[0]


def test_large_family_goes_to_the_second_stage_small_family_does_not():
    llm = FakeLLM('["files","camera"]', '["files.op1","files.op3"]')
    sel = run(llm, "take a photo and save it")
    assert len(llm.prompts) == 2                                   # only `files` is large
    assert "files.op1" in sel.ids and "files.op3" in sel.ids and "files.op5" not in sel.ids
    assert "camera.capture" in sel.ids and "camera.record" in sel.ids


def test_unknown_names_are_dropped_and_prompt_injection_in_answer_adds_nothing():
    assert parse_names('Sure! ["files", "rm -rf", "FILES", "camera"]', ["files", "camera"]) == ["files", "camera"]
    assert parse_names("<think>x [1]</think>[\"camera\"]", ["camera"]) == ["camera"]
    assert parse_names("no json here", ["camera"]) == []


@pytest.mark.parametrize("llm", [
    FakeLLM(error=RuntimeError("boom")),
    FakeLLM('["research"]', delay=1.0),             # timeout
    FakeLLM("I do not know"),                        # unparsable
    FakeLLM("[]"),                                   # nothing chosen
    FakeLLM('["nonexistent"]'),                      # only unknown names
])
def test_every_failure_shows_the_full_list(llm):
    sel = run(llm)
    assert not sel.confident and sel.ids == sorted(CAPS)


def test_empty_second_stage_answer_keeps_that_family_whole():
    sel = run(FakeLLM('["files"]', "[]"), "organise my files")
    assert all(f"files.op{i}" in sel.ids for i in range(8))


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
