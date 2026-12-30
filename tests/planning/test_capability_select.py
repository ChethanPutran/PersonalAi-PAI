"""Capability retrieval: the planner is shown the capabilities that fit the request, or everything."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
import pai.planning.goal_decomposer as gd
from pai.common.enums.planning import CapabilityRetrievalMode
from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.capability_retrieval import CapabilityRetriever
from pai.planning.capability_select import missing_from, restrict, select_capabilities
from pai.planning.goal_decomposer import GoalDecomposer
from pai.prompts.registry import PromptRegistry

P = {"type": "object", "properties": {}}


def cap(desc):
    return {"description": desc, "parameters": P}


CAPS = {
    "chat.reply": cap("Reply to the user"),
    "schedule.create": cap("Schedule something for later"),
    "schedule.list": cap("List schedules"),
    "task.list": cap("List tasks"),
    "shell.exec": cap("Run a shell command"),
    "camera.capture": cap("Take a photo with the camera"),
    "camera.record": cap("Record a video"),
    "files.list": cap("List directory contents"),
    "files.read": cap("Read a file"),
    "files.copy": cap("Copy a file"),
    "browser.navigate": cap("Open a web page"),
    "audio.volume": cap("Set the volume"),
    "flashlight.set": cap("Turn the flashlight on or off"),
    "location.get": cap("Where the device is"),
    "contacts.search": cap("Find a contact"),
    "clipboard.read": cap("Read the clipboard"),
}


def test_picks_the_matching_family_and_keeps_siblings_together():
    s = select_capabilities("take my photo", CAPS, min_total=5)
    assert s.confident
    assert {"camera.capture", "camera.record"} <= set(s.ids)  # siblings travel together
    assert "flashlight.set" not in s.ids and "location.get" not in s.ids
    assert "chat.reply" in s.ids  # always offered; the scheduler, the task list and the shell have to fit the request
    assert not {"schedule.create", "schedule.list", "task.list", "shell.exec"} & set(s.ids)


@pytest.mark.parametrize("goal", ["remind me to take a photo", "every weekday take a photo", "take a photo daily"])
def test_a_reminder_or_a_repeated_action_brings_the_scheduler_in(goal):
    assert "schedule.create" in select_capabilities(goal, CAPS, min_total=5).ids


def test_synonyms_reach_capabilities_whose_text_lacks_the_word():
    s = select_capabilities("turn on the torch please", CAPS, min_total=5)
    assert s.confident and "flashlight.set" in s.ids


def test_doubt_means_everything():
    assert not select_capabilities("hmm", CAPS, min_total=5).confident  # too short
    assert not select_capabilities("quantum chromodynamics explained", CAPS, min_total=5).confident  # no match
    s = select_capabilities("take my photo", {k: v for k, v in list(CAPS.items())[:5]}, min_total=12)
    assert not s.confident and s.reason == "few_capabilities"
    assert set(s.ids) == set(list(CAPS)[:5])


def test_sticky_capabilities_are_kept():
    s = select_capabilities("take my photo", CAPS, min_total=5, sticky=["location.get"])
    assert "location.get" in s.ids


def test_restrict_and_missing():
    s = select_capabilities("take my photo", CAPS, min_total=5)
    shown = restrict(CAPS, s)
    assert set(shown) == set(s.ids) < set(CAPS)
    assert missing_from(["camera.capture", "location.get", None], shown) == ["location.get"]
    assert restrict(CAPS, select_capabilities("hmm", CAPS, min_total=5)) == CAPS


# ── decomposer wiring ──────────────────────────────────────────────────────


class _Span:
    def set_attribute(self, *a): ...
    def set_error(self, *a): ...


class _Tracer:
    def span(self, *a, **k):
        class C:
            async def __aenter__(s):
                return _Span()

            async def __aexit__(s, *e):
                return False

        return C()


def _decomposer(monkeypatch, replies, prompts):
    class LLM:
        async def generate_request(self, req, route=None):
            prompts.append(req.messages[0].content)
            return SimpleNamespace(content=replies.pop(0), finish_reason="stop")

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return {k: v for k, v in CAPS.items() if k != "chat.reply"}

    class Guard:
        def inspect_request(self, **kw):
            return SimpleNamespace(user_text=kw.get("user_text", ""), memory_block="", history_block="")

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    monkeypatch.setattr(gd, "get_tracer", lambda: _Tracer())
    d = GoalDecomposer(
        LLM(),
        Router(),
        None,
        None,
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    d.capability_retrieval = True
    return d


def _plan(capability):
    return json.dumps([{"id": "task_1", "name": "x", "capability": capability, "type": "one_shot", "parameters": {}}])


async def test_prompt_shrinks_when_retrieval_is_confident(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    tasks = await d.decompose("take my photo", {"user_id": "u"})
    assert [t.capability for t in tasks] == ["camera.capture"]
    assert len(prompts) == 1
    assert "camera.capture" in prompts[0] and "flashlight.set" not in prompts[0]


async def test_plan_naming_an_unseen_capability_is_replanned_with_everything(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("flashlight.set"), _plan("flashlight.set")], prompts)
    tasks = await d.decompose("take my photo", {"user_id": "u"})
    assert [t.capability for t in tasks] == ["flashlight.set"]
    assert len(prompts) == 2
    assert "flashlight.set" not in prompts[0] and "flashlight.set" in prompts[1]


async def test_off_by_default_shows_everything(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    d.capability_retrieval = False
    await d.decompose("take my photo", {"user_id": "u"})
    assert "flashlight.set" in prompts[0]


async def test_followup_keeps_the_capabilities_the_last_plan_used(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("flashlight.set")] * 3, prompts)
    ctx = {"user_id": "u", "session_id": "s1"}
    await d.decompose("take my photo", ctx)  # the planner reached for something unshown: re-plan, remembered
    assert d._last_capabilities["s1"] == ["flashlight.set"]
    prompts.clear()
    await d.decompose("take my photo now", ctx)
    # the capability LIST line, not the prompt rules, which name location.get as an example
    assert "- flashlight.set" in prompts[0] and "- location.get\n" not in prompts[0]
    assert "s2" not in d._last_capabilities  # other sessions are unaffected


async def test_remembered_capabilities_are_bounded(monkeypatch):
    d = _decomposer(monkeypatch, [], [])
    t = [SimpleNamespace(capability="camera.capture")]
    for i in range(600):
        d._remember_capabilities(f"s{i}", t)
    d._remember_capabilities("x", [SimpleNamespace(capability="chat.reply")])  # chat only: nothing to remember
    assert len(d._last_capabilities) == 500 and "x" not in d._last_capabilities


def test_watching_a_job_reaches_the_watch_capabilities():
    caps = {
        **CAPS,
        "watch.create": cap("Watch a long-running job on one of the user's devices and notify the user"),
        "watch.status": cap("How a watched job is going right now"),
        "watch.stop": cap("Stop watching a job"),
    }
    for goal in (
        "tell me when my LLM training finishes or crashes",
        "how is my training going",
        "keep an eye on the build and let me know if it fails",
    ):
        s = select_capabilities(goal, caps, min_total=5)
        assert s.confident and {"watch.create", "watch.status", "watch.stop"} <= set(s.ids), goal


async def test_llm_selector_mode_narrows_the_planner_prompt_and_replans_on_a_miss(monkeypatch):
    from pai.planning.llm_capability_select import LLMCapabilitySelector

    prompts: list = []
    # replies are consumed in order: selector (families), planner, [planner again after a miss]
    d = _decomposer(monkeypatch, ['["camera"]', _plan("camera.capture")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    tasks = await d.decompose("snap something for me please", {"user_id": "u"})
    assert [t.capability for t in tasks] == ["camera.capture"]
    assert len(prompts) == 2 and "flashlight.set" not in prompts[1]  # prompts[0] was the selector's

    prompts.clear()
    d = _decomposer(monkeypatch, ['["camera"]', _plan("flashlight.set"), _plan("flashlight.set")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    await d.decompose("snap something for me please", {"user_id": "u"})
    assert "flashlight.set" in prompts[-1]  # re-planned with the missed family added (not the full list)


class _Chat:
    """The chat store as the chat route leaves it: the message being planned is already the newest one."""

    def __init__(self, *messages):
        self.messages = [SimpleNamespace(role=role, content=content) for role, content in messages]

    async def recent_messages(self, session_id, *, user_id=None, limit=10):
        return self.messages[-limit:]


EARLIER = (("user", "tell me about lenses"), ("assistant", "A lens bends light."))


async def test_a_short_first_message_keeps_the_selected_capabilities_ISS_0450(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    d.chat_repo = _Chat(("user", "Take a photo"))
    await d.decompose("Take a photo", {"user_id": "u", "session_id": "new"})
    assert "- camera.capture" in prompts[0] and "- flashlight.set" not in prompts[0]


async def test_a_short_keyword_match_after_earlier_talk_still_shows_everything(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    d.chat_repo = _Chat(*EARLIER, ("user", "another photo"))
    await d.decompose("another photo", {"user_id": "u", "session_id": "s"})
    assert "- flashlight.set" in prompts[0]


async def test_the_model_selectors_choice_is_kept_for_a_short_message_ISS_0450(monkeypatch):
    from pai.planning.llm_capability_select import LLMCapabilitySelector

    prompts: list = []
    d = _decomposer(monkeypatch, ['["camera"]', _plan("camera.capture")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    d.chat_repo = _Chat(*EARLIER, ("user", "Take a photo"))
    await d.decompose("Take a photo", {"user_id": "u", "session_id": "s"})
    assert "A lens bends light." in prompts[0]  # the selector read the conversation before choosing
    assert "- camera.capture" in prompts[1] and "- flashlight.set" not in prompts[1]


def test_the_message_being_planned_is_not_an_earlier_turn():
    def turns(*messages):
        return _Chat(*messages).messages

    assert not gd.has_earlier_turns([], "hi")
    assert not gd.has_earlier_turns(turns(("user", " Take a photo ")), "Take a photo")
    assert gd.has_earlier_turns(turns(("user", "something else")), "Take a photo")
    assert gd.has_earlier_turns(turns(("assistant", "Take a photo")), "Take a photo")
    assert gd.has_earlier_turns(turns(*EARLIER, ("user", "Take a photo")), "Take a photo")


async def test_hybrid_uses_keywords_when_confident_and_the_model_when_not(monkeypatch):
    from pai.planning.llm_capability_select import LLMCapabilitySelector

    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)  # no selector reply queued: it must not be called
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.HYBRID, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    await d.decompose("take my photo", {"user_id": "u"})
    assert len(prompts) == 1 and "flashlight.set" not in prompts[0]

    prompts.clear()
    d = _decomposer(monkeypatch, ['["contacts"]', _plan("contacts.search")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.HYBRID, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    await d.decompose("zzz qqq www", {"user_id": "u"})  # keywords match nothing -> model
    assert len(prompts) == 2 and "Families" in prompts[0] and "flashlight.set" not in prompts[1]


@pytest.mark.parametrize("answer", ["I do not know", "slow"])
async def test_llm_mode_falls_back_to_keywords_when_the_model_does_not_choose(monkeypatch, answer):
    from pai.planning.llm_capability_select import LLMCapabilitySelector

    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)

    class Selector:
        async def generate_request(self, request, route=None):
            if answer == "slow":
                await asyncio.sleep(5)
            return SimpleNamespace(content=answer)

    spans = _spans(monkeypatch)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(Selector(), timeout_seconds=0.3))
    await d.decompose("take my photo", {"user_id": "u"})
    assert "- camera.capture" in prompts[0] and "- flashlight.set" not in prompts[0]
    sel = next(sp.attrs for n, sp in spans if n == "capability_selector.select")
    assert sel["by"] == "keywords" and sel["confident"] and sel["fallback_from"].startswith("llm_")

    prompts.clear()
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(Selector(), timeout_seconds=0.3))
    await d.decompose("zzz qqq www", {"user_id": "u"})  # keywords cannot tell either: everything is shown
    assert "- flashlight.set" in prompts[0]


class _RecSpan(_Span):
    def __init__(self):
        self.attrs = {}

    def set_attribute(self, k, v):
        self.attrs[k] = v


def _spans(monkeypatch):
    spans: list = []

    class T(_Tracer):
        def span(self, name, **kw):
            sp = _RecSpan()
            sp.attrs.update(kw)
            spans.append((name, sp))
            return _Ctx(sp)

    monkeypatch.setattr(gd, "get_tracer", lambda: T())
    return spans


class _Ctx:
    def __init__(self, sp):
        self.sp = sp

    async def __aenter__(self):
        return self.sp

    async def __aexit__(self, *a):
        return False


async def test_trace_records_how_many_tokens_retrieval_saved(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    spans = _spans(monkeypatch)
    await d.decompose("take my photo", {"user_id": "u"})
    a = next(sp.attrs for n, sp in spans if n == "decomposer.decompose")
    assert a["retrieval_by"] == "keywords" and a["retrieval_tokens_saved"] > 0
    assert a["retrieval_tokens_full"] == a["retrieval_tokens_shown"] + a["retrieval_tokens_saved"]
    assert 0 < a["retrieval_saved_pct"] < 100 and a["retrieval_select_ms"] >= 0


async def test_trace_shows_the_widened_replan_keeps_most_of_the_saving(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("flashlight.set"), _plan("flashlight.set")], prompts)
    spans = _spans(monkeypatch)
    await d.decompose("take my photo", {"user_id": "u"})
    attrs = [sp.attrs for n, sp in spans if n == "decomposer.decompose"]
    assert attrs[0]["retrieval_tokens_saved"] > 0
    assert attrs[1]["retrieval"] == "widened" and "flashlight.set" in attrs[1]["retrieval_shown_ids"]
    assert 0 < attrs[1]["retrieval_tokens_saved"] and attrs[1]["retrieval_shown"] < attrs[1]["retrieval_of"]


async def test_a_tool_nobody_offers_does_not_bring_every_tool_into_the_correction(monkeypatch):
    """Production, 2026-12-30 (ISS-0490): `notifications.send` was not offered, the refusal listed all 208 tools, and
    the correction was planned with all of them (35k prompt tokens instead of 9k)."""
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("notifications.send"), _plan("camera.capture")], prompts)
    spans = _spans(monkeypatch)
    with pytest.raises(gd.PlanValidationError) as refused:
        await d.decompose("take my photo", {"user_id": "u"})
    await d.decompose("take my photo", {"user_id": "u", "plan_feedback": [str(refused.value)]})
    first, second = [sp.attrs for n, sp in spans if n == "decomposer.decompose"]
    assert second["retrieval"] == "widened" and second["retrieval_shown"] == first["retrieval_shown"]
    assert "- flashlight.set" not in prompts[1]


async def test_a_wrong_name_brings_in_the_family_of_the_suggested_one(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("contacts.find"), _plan("contacts.search")], prompts)
    with pytest.raises(gd.PlanValidationError) as refused:
        await d.decompose("take my photo", {"user_id": "u"})
    assert "- contacts.search" not in prompts[0]
    tasks = await d.decompose("take my photo", {"user_id": "u", "plan_feedback": [str(refused.value)]})
    assert [t.capability for t in tasks] == ["contacts.search"]
    assert "- contacts.search" in prompts[1] and "- flashlight.set" not in prompts[1]


async def test_the_tools_the_file_rules_name_come_with_the_family(monkeypatch):
    """The model kept only `files.copy`; the prompt's file rules say to use `files.list`, so it is offered too."""
    from pai.planning import llm_capability_select as lcs

    monkeypatch.setattr(lcs, "SMALL_FAMILY", 1)
    prompts: list = []
    d = _decomposer(monkeypatch, ['["files"]', '["files.copy"]', _plan("files.list")], prompts)
    d.task_references = True
    d.capability_retriever = CapabilityRetriever(
        CapabilityRetrievalMode.LLM, llm=lcs.LLMCapabilitySelector(d.llm, timeout_seconds=1.0)
    )
    tasks = await d.decompose("tidy up the old papers in my folder", {"user_id": "u"})
    assert [t.capability for t in tasks] == ["files.list"]
    assert len(prompts) == 3  # family, tools, ONE plan: naming `files.list` used to cost a second planner call
    assert "- files.list" in prompts[2] and "- flashlight.set" not in prompts[2]


async def test_trace_lists_the_shown_capabilities_and_the_selector_spans(monkeypatch):
    from pai.planning.llm_capability_select import LLMCapabilitySelector

    prompts: list = []
    d = _decomposer(monkeypatch, ['["camera"]', _plan("camera.capture")], prompts)
    d.capability_retriever = CapabilityRetriever(CapabilityRetrievalMode.LLM, llm=LLMCapabilitySelector(d.llm, timeout_seconds=1.0))
    spans = _spans(monkeypatch)
    await d.decompose("snap something for me please", {"user_id": "u"})
    a = next(sp.attrs for n, sp in spans if n == "decomposer.decompose")
    assert "camera.capture" in a["retrieval_shown_ids"] and "flashlight.set" not in a["retrieval_shown_ids"]
    assert "flashlight" in a["retrieval_hidden_families"] and "camera" not in a["retrieval_hidden_families"]
    sel = next(sp.attrs for n, sp in spans if n == "capability_selector.select")
    assert sel["by"] == "llm" and sel["mode"] == "llm" and sel["confident"] is True and sel["selected"] > 0


async def test_keyword_mode_also_has_a_selector_span(monkeypatch):
    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("camera.capture")], prompts)
    spans = _spans(monkeypatch)
    await d.decompose("take my photo", {"user_id": "u"})
    sel = next(sp.attrs for n, sp in spans if n == "capability_selector.select")
    assert sel["mode"] == "keywords" and sel["by"] == "keywords" and sel["reason"] == "ranked"


def test_widen_adds_only_the_family_named_by_a_miss():
    from pai.planning.capability_select import named_in, widen

    caps = {c: {} for c in ("files.read", "artifact.create", "transfer.send", "web.search", "maps.geocode")}
    shown = {"files.read": {}, "transfer.send": {}}
    wide = widen(shown, caps, ["artifact.create"])
    assert set(wide) == {"files.read", "artifact.create", "transfer.send"}  # no web, no maps
    assert named_in(["task_2: takes a file from artifact.create or nothing.known"], caps) == ["artifact.create"]


def test_notify_always_brings_the_notifications_family_in():
    from pai.planning.capability_select import select_capabilities

    caps = {
        c: {"description": "x"}
        for c in (
            [f"files.op{i}" for i in range(6)]
            + [f"transfer.op{i}" for i in range(4)]
            + [f"watch.op{i}" for i in range(4)]
            + [f"text.op{i}" for i in range(3)]
            + [
                "notifications.send",
                "notifications.read",
                "maps.geocode",
                "web.search",
                "calc.eval",
                "time.now",
                "chat.reply",
                "schedule.create",
            ]
        )
    }
    sel = select_capabilities("send the file to my phone and notify me when it arrives", caps, top_families=2)
    assert "notifications.send" in sel.ids


async def test_a_replan_does_not_write_the_capability_list_twice(monkeypatch):
    """Trace 6faad075: decomposer.decompose.capabilities (1832 bytes) was written by the first call and again by its replan."""
    from pai_trace.store import TraceStore
    from pai_trace.tracer import Tracer, get_tracer, set_tracer

    prompts: list = []
    d = _decomposer(monkeypatch, [_plan("flashlight.set"), _plan("flashlight.set")], prompts)
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    real = Tracer(store)
    monkeypatch.setattr(gd, "get_tracer", lambda: real)
    set_tracer(real)
    try:
        with real.start_trace("run", trace_id="t-once"):
            await d.decompose("take my photo", {"user_id": "u"})
    finally:
        set_tracer(before)
    ends = [e for e in store.get_trace("t-once") if e.name == "decomposer.decompose" and e.kind == "span.end"]
    assert len(ends) == 2  # the replan is a nested call: the inner span ends first
    written = [e for e in ends if "capabilities" in e.attributes]
    pointing = [e for e in ends if "capabilities_same_as_span" in e.attributes]
    assert len(written) == 1 and len(pointing) == 1
    assert pointing[0].attributes["capabilities_same_as_span"] == written[0].span_id


def test_a_plural_and_its_singular_stem_alike_ISS_0314():
    """ "notes" stemmed to "not" and "note" to "note": a goal saying "in a note" never matched the notes capabilities, so
    the planner was not shown them and wrote a file instead (live tiers, 4 scenarios, 5 of 5 runs)."""
    from pai.planning.capability_select import tokens

    for one, many in (
        ("note", "notes"),
        ("file", "files"),
        ("device", "devices"),
        ("box", "boxes"),
        ("query", "queries"),
    ):
        assert tokens(one) == tokens(many), (one, many)
    assert tokens("boxes matches") == ["box", "match"]


def test_a_goal_that_says_note_selects_the_notes_family():
    from pai.planning.capability_select import select_capabilities

    caps = {f"filler{i}.act": {"description": f"filler {i}"} for i in range(14)}
    caps.update({"notes.create": {"description": "Save a note"}, "files.write": {"description": "Write a file"}})
    sel = select_capabilities("save the links in a note called Asyncio", caps, top_families=2)
    assert "notes.create" in sel.ids


def test_a_distance_question_without_the_word_map_reaches_the_maps_capabilities():
    """The maps rules of the planner prompt render only when maps is shown (goal_decomposition v1.3.16), so retrieval
    must find maps for goals that never say "map" (live tier B b_walking_distance)."""
    caps = {
        **CAPS,
        "maps.calculate_distance": cap("Distance between two places"),
        "maps.get_directions": cap("Directions from one place to another"),
        "maps.geocode": cap("Coordinates of an address"),
    }
    for goal in ("How far is it to walk from the Eiffel Tower to the Louvre?", "how long to drive to the airport"):
        s = select_capabilities(goal, caps, min_total=5)
        assert s.confident and "maps.calculate_distance" in s.ids, goal


def test_every_live_tier_goal_keeps_its_expected_capabilities_visible():
    """Replay every tier scenario (and its committed paraphrases) against the real capability catalog offline.

    These are the goals the live harness uses to grade the planner; if retrieval hides a family the plan needs, the
    model either fails the tier or writes a wrong capability, so retrieval must show at least one capability of every
    expected group for every wording.
    """
    from pai.planning.capability_select import restrict
    from tests.planning.live.tiers import paraphrase
    from tests.planning.live.tiers.catalog import capabilities
    from tests.planning.live.tiers.registry import ALL

    caps = {
        cid: {"description": info.description, "parameters": info.parameters} for cid, info in capabilities().items()
    }
    paraphrases = paraphrase.committed().scenarios
    missed: list[tuple[str, str, tuple[str, ...]]] = []
    for scenario in ALL:
        goals = [scenario.goal]
        if scenario.id in paraphrases:
            goals.extend(paraphrases[scenario.id].paraphrases)
        for goal in goals:
            shown = restrict(caps, select_capabilities(goal, caps))
            for group in scenario.expect.uses:
                if not any(capability in shown for capability in group):
                    missed.append((scenario.id, goal, group))
    assert not missed, missed[:5]
