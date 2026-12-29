"""The retrieval modes: who chooses the tools, in which order, and what happens when one cannot tell."""

import asyncio

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.common.enums.planning import CapabilityRetrievalMode as Mode
from pai.common.enums.planning import CapabilityWordRanking
from pai.config.models.orchestration import OrchestratorConfig
from pai.planning.capability_index import CapabilityIndex, parts_of
from pai.planning.capability_retrieval import STEPS, CapabilityRetriever, Chooser
from pai.planning.capability_select import Selection, select_capabilities

TOPICS = ("camera", "torch", "music", "paper", "file", "map", "clock", "mail")
WORDS = {
    "camera": ("photo", "camera", "selfie"),
    "torch": ("torch", "flashlight", "dark"),
    "music": ("song", "music"),
    "paper": ("paper", "arxiv"),
    "file": ("file", "folder"),
    "map": ("route", "map"),
    "clock": ("time", "clock"),
    "mail": ("mail", "inbox"),
}
CAPS = {f"{topic}.{verb}": {"description": f"{verb} a {topic}"} for topic in TOPICS for verb in ("get", "set")}
CAPS["chat.reply"] = {"description": "Reply"}


async def embed(texts):
    """One axis per topic: texts about the same thing point the same way."""
    return [[1.0 if any(w in t.lower() for w in (topic, *WORDS[topic])) else 0.0 for topic in TOPICS] for t in texts]


class Model:
    """Stands in for ``LLMCapabilitySelector``."""

    def __init__(self, family=None, reason="llm_failed"):
        self.family, self.reason, self.offered = family, reason, []

    async def select(self, goal, capabilities, *, history="", sticky=()):
        self.offered.append(sorted(capabilities))
        if self.family is None:
            return Selection(sorted(capabilities), False, self.reason)
        return Selection([c for c in capabilities if c.startswith(self.family)], True, f"llm:{self.family}")


def retriever(mode, model=None, **kw):
    index = CapabilityIndex(kw.pop("embed", embed), families=kw.pop("families", 2), **kw)
    return CapabilityRetriever(mode, llm=model, index=index, keyword_families=1)


def families(choice):
    return {c.split(".")[0] for c in choice.selection.ids} - {"chat"}


async def test_rag_finds_a_tool_by_meaning_not_by_its_words():
    choice = await retriever(Mode.RAG, families=1).choose("take a selfie of us", CAPS)
    assert choice.by is Chooser.RAG and families(choice) == {"camera"} and "chat.reply" in choice.selection.ids


async def test_every_part_of_a_request_is_looked_up():
    assert parts_of("take a selfie and play a song") == [
        "take a selfie and play a song",
        "take a selfie",
        "play a song",
    ]
    choice = await retriever(Mode.RAG, families=1).choose("take a selfie and play a song then find the route", CAPS)
    assert {"camera", "music", "map"} <= families(choice)


async def test_the_model_chooses_only_from_what_rag_left():
    model = Model("camera")
    choice = await retriever(Mode.RAG_LLM_KEYWORDS, model).choose("take a selfie with the torch on", CAPS)
    assert {c.split(".")[0] for c in model.offered[0]} == {"camera", "torch", "chat"}
    assert choice.by is Chooser.LLM and families(choice) == {"camera"}


async def test_keywords_choose_from_what_rag_left_when_the_model_fails():
    goal = "take a selfie with the torch camera"
    r = retriever(Mode.RAG_LLM_KEYWORDS, Model())
    choice = await r.choose(goal, {**CAPS, **{f"torch.x{i}": {"description": "torch"} for i in range(12)}})
    assert choice.by is Chooser.KEYWORDS and choice.notes["fallback_from"] == "llm_failed"
    assert families(choice) <= {"camera", "torch"}


async def test_every_step_says_what_it_kept_and_left_out():
    choice = await retriever(Mode.RAG_LLM_KEYWORDS, Model("camera")).choose("take a selfie with the torch on", CAPS)
    rag, llm = (step.trace() for step in choice.steps)
    assert (rag["by"], rag["offered"], llm["by"], llm["offered"]) == ("rag", len(CAPS), "llm", len(rag["kept"]))
    assert "music.get" in rag["left_out"] and "torch.get" in rag["kept"]
    assert llm["kept"] == ["camera.get", "camera.set"] and "torch.get" in llm["left_out"]
    assert set(rag["kept"]) | set(rag["left_out"]) == set(CAPS)


async def test_a_step_that_could_not_tell_lists_nothing():
    choice = await retriever(Mode.LLM, Model()).choose("take a photo with the camera", CAPS)
    model, keywords = (step.trace() for step in choice.steps)
    assert (model["reason"], model["confident"]) == ("llm_failed", False) and "kept" not in model
    assert keywords["by"] == "keywords" and keywords["offered"] == len(CAPS)


async def test_when_nobody_can_tell_the_narrowed_list_is_shown():
    choice = await retriever(Mode.RAG_KEYWORDS).choose(
        "a selfie outside today", CAPS
    )  # too few tools left for keywords
    assert choice.by is Chooser.RAG and families(choice) == {"camera"}


async def broken(texts):
    raise RuntimeError("no embedding model")


@pytest.mark.parametrize("mode", [Mode.RAG_KEYWORDS, Mode.RAG_LLM_KEYWORDS])
async def test_without_an_index_the_other_choosers_see_everything(mode):
    choice = await retriever(mode, Model(), embed=broken).choose("find a paper on arxiv", CAPS)
    assert choice.by is Chooser.KEYWORDS and "paper" in families(choice) and choice.notes["rag_reason"] == "rag_failed"
    alone = await retriever(Mode.RAG, embed=broken).choose("find a paper on arxiv", CAPS)
    assert not alone.selection.confident and alone.selection.ids == sorted(CAPS)


async def test_an_index_still_being_built_is_passed_over_and_ready_later():
    async def slow(texts):
        await asyncio.sleep(0.15)
        return await embed(texts)

    r = retriever(Mode.RAG, embed=slow, families=1, timeout_seconds=0.2)
    r.index._timeout = 0.05
    assert (await r.choose("take a selfie now", CAPS)).selection.reason == "rag_not_ready"
    await asyncio.sleep(0.2)  # it went on without the request
    r.index._timeout = 1.0
    assert (await r.choose("take a selfie now", CAPS)).by is Chooser.RAG


async def test_a_short_follow_up_is_not_looked_up():
    model = Model("music")
    r = retriever(Mode.RAG_LLM_KEYWORDS, model)
    choice = await r.choose("another photo", CAPS, history="user: play a song", depends_on_history=True)
    assert model.offered == [sorted(CAPS)] and families(choice) == {"music"}


async def test_a_model_that_needs_nearly_everything_is_not_overruled_by_keywords():
    choice = await retriever(Mode.LLM, Model(reason="nothing_to_cut")).choose("find a paper on arxiv", CAPS)
    assert choice.by is Chooser.LLM and not choice.selection.confident


async def test_a_vector_is_made_once_per_text():
    seen = []

    async def counting(texts):
        seen.extend(texts)
        return await embed(texts)

    r = retriever(Mode.RAG, embed=counting)
    await r.choose("take a selfie now", CAPS)
    first = len(seen)
    await r.choose("take a selfie now", CAPS)
    assert len(seen) == first + 1  # only the request


def test_bm25_ranks_the_tool_whose_words_match():
    s = select_capabilities("search arxiv for a paper", CAPS, top_families=1, ranking=CapabilityWordRanking.BM25)
    assert s.confident and "paper.get" in s.ids and "camera.get" not in s.ids
    assert select_capabilities("quantum chromodynamics", CAPS, ranking=CapabilityWordRanking.BM25).reason == "no_match"


def test_every_mode_has_steps_and_is_accepted_by_the_settings():
    assert set(STEPS) == set(Mode)
    for mode in Mode:
        assert OrchestratorConfig(capability_retrieval_mode=mode.value).capability_retrieval_mode is mode
