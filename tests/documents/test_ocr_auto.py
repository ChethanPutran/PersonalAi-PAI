"""``ocr.engine: auto`` (PAI-BIP-010 phase D): engines as providers, per-page failover, the ask-first rule.

No PIL needed: a tiny fake ``tesseract`` script and a fake vision model; nothing leaves the test.
"""

import stat
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from pai.common.provider import ProviderFailure, ProviderMode, ReadinessState
from pai.config.models.ocr import OcrConfig
from pai.documents.ocr import OcrEngines, OcrError, PageInput, Tesseract, build_ocr_tools, run

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
TIFF = b"II*\x00" + b"0" * 32

FAKE = """#!/bin/sh
case "$4" in xxx) echo "Failed loading language 'xxx'" >&2; exit 1;; esac
case "$4" in bad) echo "boom" >&2; exit 1;; esac
printf 'LOCAL lang=%s' "$4"
"""


class LLM:
    def __init__(self):
        self.calls = 0

    async def generate_request(self, request, route=None):
        self.calls += 1
        return SimpleNamespace(content="FROM VISION", model="m")


@pytest.fixture
def tesseract(tmp_path):
    fake = tmp_path / "tesseract"
    fake.write_text(FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    return str(fake)


def engines(cmd, llm=None, **cfg):
    return OcrEngines(OcrConfig(tesseract_cmd=cmd, **cfg), llm=llm)


def test_settings_default_order_is_local_only_and_the_order_is_validated():
    assert OcrConfig(engine="auto").effective_order() == ["tesseract"]
    assert not OcrConfig(engine="auto").may_send_pictures_out()
    assert OcrConfig(engine="auto", auto_order=["tesseract", "vision"]).may_send_pictures_out()
    assert OcrConfig(engine="tesseract", auto_order=["vision"]).effective_order() == ["tesseract"]
    for bad in ([], ["auto"], ["vision", "vision"]):
        with pytest.raises(ValidationError):
            OcrConfig(engine="auto", auto_order=bad)


def test_readiness_says_what_is_missing_without_calling_an_engine(tmp_path):
    views = engines(str(tmp_path / "missing")).family_views()
    assert len(views) == 1 and views[0].family == "ocr" and views[0].mode is ProviderMode.NAMED
    rows = {r.provider: r for r in views[0].providers}
    assert rows["tesseract"].state is ReadinessState.UNAVAILABLE and "not installed" in rows["tesseract"].detail
    assert rows["vision"].state is ReadinessState.UNAVAILABLE and not views[0].probe_allowed


@pytest.mark.asyncio
async def test_a_page_tesseract_cannot_read_goes_to_vision_and_says_so(tesseract):
    llm = LLM()
    eng = engines(tesseract, llm, engine="auto", auto_order=["tesseract", "vision"], languages="xxx")
    res = await run(eng, [PageInput(1, image=PNG)], "xxx")
    page = res["pages"][0]
    assert res["text"] == "[page 1]\nFROM VISION" and page["engine"] == "vision" and llm.calls == 1
    assert page["engines_tried"][0]["provider"] == "tesseract" and page["engines_tried"][0]["failure"] == "unsupported"


@pytest.mark.asyncio
async def test_each_page_uses_the_first_engine_that_can_read_it(tesseract):
    llm = LLM()
    eng = engines(tesseract, llm, engine="auto", auto_order=["tesseract", "vision"])
    res = await run(eng, [PageInput(1, image=PNG), PageInput(2, image=PNG)], "eng")
    assert [p["engine"] for p in res["pages"]] == ["tesseract", "tesseract"] and llm.calls == 0
    assert "LOCAL lang=eng" in res["text"] and "engines_tried" not in res["pages"][0]


@pytest.mark.asyncio
async def test_without_vision_in_the_order_nothing_leaves_the_server(tmp_path):
    llm = LLM()
    eng = engines(str(tmp_path / "missing"), llm, engine="auto")
    res = await run(eng, [PageInput(1, image=PNG)], "eng")
    assert llm.calls == 0 and res["pages"][0]["source"] == "none" and "not installed" in res["notes"][0]


@pytest.mark.asyncio
async def test_a_single_image_that_no_engine_reads_raises(tmp_path):
    eng = engines(str(tmp_path / "missing"), None, engine="auto", auto_order=["tesseract", "vision"])
    with pytest.raises(OcrError) as err:
        await run(eng, [PageInput(None, image=PNG)], "eng")
    assert err.value.failure is ProviderFailure.NOT_CONFIGURED


@pytest.mark.asyncio
async def test_engine_errors_carry_failure_kinds(tesseract, tmp_path):
    t = Tesseract(OcrConfig(tesseract_cmd=tesseract))
    with pytest.raises(OcrError) as err:
        await t.recognize(b"not an image", "eng")
    assert err.value.failure is ProviderFailure.UNSUPPORTED
    with pytest.raises(OcrError) as err:
        await t.recognize(PNG, "bad")
    assert err.value.failure is ProviderFailure.BAD_REPLY
    with pytest.raises(OcrError) as err:
        await Tesseract(OcrConfig(tesseract_cmd=str(tmp_path / "none"))).recognize(PNG, "eng")
    assert err.value.failure is ProviderFailure.NOT_CONFIGURED
    with pytest.raises(OcrError) as err:
        await engines(tesseract, LLM(), engine="vision").recognize(TIFF, "eng")
    assert err.value.failure is ProviderFailure.UNSUPPORTED


def test_the_capability_asks_first_only_when_vision_may_read_a_page(tesseract):
    svc = SimpleNamespace(uploads=None)

    def cap(**cfg):
        c = OcrConfig(tesseract_cmd=tesseract, **cfg)
        return build_ocr_tools(svc, c, llm=LLM(), engines=OcrEngines(c, llm=LLM()))[0]

    assert not cap().requires_confirmation
    assert not cap(engine="auto").requires_confirmation
    both = cap(engine="auto", auto_order=["tesseract", "vision"])
    assert both.requires_confirmation and "may be sent to the vision model" in both.confirmation_reason
    assert cap(engine="vision").requires_confirmation
