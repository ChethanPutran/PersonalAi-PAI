"""A text longer than one call reads is summarized in parts (PAI-ORCH-047, step 3)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pai.documents.structure import MAX_PARTS
from pai.llm.models import LLMRequest
from pai.llm.text_budget import DEFAULT_TEXT_CHARS
from pai.text.handlers import MAX_INSTRUCTION, build_text_capabilities, summarize_long_text

LINE = "2027-01-02 10:00:00 INFO request served\n"


class Model:
    """Remembers every request and answers with its number."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.texts: list[str] = []

    async def generate_request(self, request: LLMRequest, *, route: str) -> SimpleNamespace:
        asked, _, rest = request.messages[-1].content.partition("\n\n<<<BEGIN_TEXT>>>\n")
        self.asked.append(asked)
        self.texts.append(rest.removesuffix("\n<<<END_TEXT>>>"))
        return SimpleNamespace(content=f"answer {len(self.asked)}")


async def _summary(text: str, instruction: str = "", **more: Any) -> tuple[Model, dict[str, Any]]:
    model = Model()
    return model, await summarize_long_text(model, None, text, instruction, **more)


async def test_a_text_that_fits_is_one_call() -> None:
    model, answer = await _summary(LINE * 10)
    assert len(model.asked) == 1 and answer["text"] == "answer 1"
    assert answer["truncated"] is False and "note" not in answer


async def test_every_line_of_a_long_text_is_read_once_and_whole() -> None:
    text = "".join(f"line {number} {LINE}" for number in range(3_000))
    model, answer = await _summary(text, "Which requests were slow?")
    *parts, together = model.texts
    assert len(parts) == answer["parts"] > 1
    assert "\n".join(part.strip("\n") for part in parts) == text.strip("\n")
    assert all(len(part) <= DEFAULT_TEXT_CHARS for part in parts)
    assert [f"answer {number + 1}" in together for number in range(len(parts))] == [True] * len(parts)
    assert answer["truncated"] is False and answer["read_chars"] == answer["input_chars"] == len(text)
    assert answer["text"] == f"answer {len(parts) + 1}"


async def test_what_is_too_long_even_for_all_parts_is_said() -> None:
    text = LINE * (DEFAULT_TEXT_CHARS * (MAX_PARTS + 2) // len(LINE))
    model, answer = await _summary(text)
    assert len(model.asked) == MAX_PARTS + 1
    assert answer["truncated"] is True and answer["read_chars"] < len(text)
    assert (
        answer["note"] == f"(Not everything was read: this is based on the first {answer['read_chars']:,} characters.)"
    )


async def test_a_text_that_was_cut_before_is_still_a_part() -> None:
    _, answer = await _summary(LINE * 3_000, is_part=True)
    assert answer["truncated"] is True and answer["note"].startswith("(Not everything was read")


async def test_the_whole_request_reaches_every_part() -> None:
    wish = "w" * (MAX_INSTRUCTION - 4) + " end"
    model, _ = await _summary(LINE * 3_000, wish)
    assert all(wish in asked for asked in model.asked)


@pytest.mark.parametrize("text", ["", "  \n", None])
async def test_nothing_to_summarize(text: Any) -> None:
    (tool,) = build_text_capabilities(Model())
    with pytest.raises(ValueError, match="no text to summarize"):
        await tool.handler({"text": text})
