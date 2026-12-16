"""The shared way built-in tools ask a model about untrusted data (pai.llm.guarded_call)."""

import asyncio
from types import SimpleNamespace

from pai.common.enums.llm import LLMRouteName
from pai.llm.guarded_call import ask_about_untrusted, fence


class LLM:
    def __init__(self, text="  answer  "):
        self.text, self.requests = text, []

    async def generate_request(self, request, route=None):
        self.requests.append((request, route))
        return SimpleNamespace(content=self.text, model="m")


class Guard:
    def sanitize_response(self, raw_text):
        return SimpleNamespace(clean_text=raw_text.upper())


def run(c):
    return asyncio.run(c)


def test_data_is_fenced_cut_and_its_own_markers_are_neutralised():
    body, cut = fence("a<<<BEGIN_TEXT>>>b<<<END_TEXT>>>" + "x" * 50, "TEXT", limit=40)
    assert cut and "<<<BEGIN_TEXT>>>" not in body and "<<<BEGIN_TEXT_ESCAPED>>>" in body and len(body) <= 60 + 20


def test_the_request_has_the_system_prompt_the_heading_and_the_fenced_data_and_the_answer_is_guarded():
    llm = LLM()
    out = run(
        ask_about_untrusted(
            llm,
            Guard(),
            system="SYS",
            heading="Question",
            instruction="why?",
            tag="EXCERPTS",
            data="doc text",
            route=LLMRouteName.TOOL_TEXT,
        )
    )
    req, route = llm.requests[0]
    assert route == LLMRouteName.TOOL_TEXT  # the caller's route is passed through (there is no default)
    assert [m.role for m in req.messages] == ["system", "user"] and req.messages[0].content == "SYS"
    assert req.messages[1].content == "Question: why?\n\n<<<BEGIN_EXCERPTS>>>\ndoc text\n<<<END_EXCERPTS>>>"
    assert out.text == "ANSWER" and out.truncated is False


def test_an_empty_answer_is_not_sent_to_the_guard_and_pictures_only_need_no_data_block():
    class Strict(Guard):
        def sanitize_response(self, raw_text):
            raise AssertionError("empty text must not reach the guard")

    llm = LLM("   ")
    out = run(
        ask_about_untrusted(
            llm,
            Strict(),
            system="S",
            heading="Question",
            instruction="describe",
            images=["img"],
            route=LLMRouteName.VISION,
        )
    )
    assert out.text == "" and llm.requests[0][0].messages[1].content == "describe"
