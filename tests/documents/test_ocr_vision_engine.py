"""The OCR vision engine goes through the shared guarded call (no PIL needed)."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.documents.ocr import OcrError, Vision

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class LLM:
    def __init__(self, text="  hello  ", boom=None):
        self.text, self.boom, self.seen = text, boom, []

    async def generate_request(self, request, route=None):
        self.seen.append((request, route))
        if self.boom:
            raise self.boom
        return SimpleNamespace(content=self.text, model="m")


class Guard:
    def sanitize_response(self, raw_text):
        return SimpleNamespace(clean_text=raw_text + "!")


def test_the_picture_is_sent_to_the_vision_route_and_the_text_is_guarded():
    llm = LLM()
    out = asyncio.run(Vision(llm, Guard()).recognize(PNG, "eng"))
    req, route = llm.seen[0]
    assert out == "hello!" and route == "vision" and req.temperature == 0.0 and req.max_tokens == 3000
    assert req.messages[1].images and req.messages[1].content == "Transcribe all the text in this image."


def test_a_failing_model_is_reported_as_an_ocr_error_without_the_picture_or_the_message():
    with pytest.raises(OcrError, match="could not read this picture"):
        asyncio.run(Vision(LLM(boom=RuntimeError("secret detail")), None).recognize(PNG, "eng"))
