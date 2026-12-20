"""``ocr:`` settings (pai.documents.ocr). Read text from images and scanned PDFs. Changing the engine needs a restart
(the vision engine asks first, the tesseract engine does not).

``engine: auto`` (PAI-BIP-010 phase D) tries ``auto_order`` page by page and fails over to the next engine when one
cannot read a page for an engine reason. Unset ``auto_order`` = ``[tesseract]`` only: the vision engine sends the picture
off the server, so it is used only when the admin lists it (and then ``document.ocr`` asks first)."""

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator

from .provider_order import (
    DEFAULT_COOLDOWN_SECONDS,
    MAX_COOLDOWN_SECONDS,
    MIN_COOLDOWN_SECONDS,
    check_auto_order,
    order_field_schema,
    provider_field_schema,
)


class OcrEngine(StrEnum):
    TESSERACT = "tesseract"  # local: the `tesseract` program on the server (apt install tesseract-ocr), nothing leaves the server
    VISION = "vision"  # the vision model (llm_routes.vision): better on handwriting and layouts, the picture leaves the server
    AUTO = "auto"  # try auto_order page by page, failing over to the next ready engine (PAI-BIP-010 phase D)


#: the real engines (every member but AUTO)
OCR_ENGINES: tuple[OcrEngine, ...] = tuple(e for e in OcrEngine if e is not OcrEngine.AUTO)
#: ``auto`` with no auto_order: the local engine only (nothing leaves the server unless the admin lists vision)
OCR_LOCAL_ORDER: tuple[OcrEngine, ...] = (OcrEngine.TESSERACT,)
OCR_FAMILY = "ocr"


class OcrConfig(BaseModel):
    engine: OcrEngine = Field(default=OcrEngine.TESSERACT, json_schema_extra=provider_field_schema(OCR_FAMILY))
    # Only with engine: auto. Tried in this order for each page; unset = tesseract only. Listing vision means a page
    # tesseract cannot read may be sent to the vision model's provider, so document.ocr then asks first.
    auto_order: list[OcrEngine] | None = Field(
        default=None, json_schema_extra=order_field_schema(OCR_FAMILY, [e.value for e in OCR_ENGINES])
    )
    # How long an engine that keeps failing is skipped in auto mode.
    auto_cooldown_seconds: float = Field(
        default=DEFAULT_COOLDOWN_SECONDS, ge=MIN_COOLDOWN_SECONDS, le=MAX_COOLDOWN_SECONDS
    )
    languages: str = Field(
        default="eng", pattern=r"^[a-z]{3}(_[a-z]+)?(\+[a-z]{3}(_[a-z]+)?){0,3}$"
    )  # tesseract codes: eng, eng+hin
    tesseract_cmd: str = "tesseract"
    max_pages: int = Field(default=20, ge=1, le=200)  # pages read by one request
    timeout_seconds: float = Field(default=90, gt=0, le=600)  # per page
    max_image_mb: int = Field(default=10, ge=1, le=25)
    min_text_chars: int = Field(default=25, ge=1)  # a PDF page with at least this much text is not OCR'd

    _check_order = field_validator("auto_order")(check_auto_order)

    def effective_order(self) -> list[str]:
        """The engines in use: ``auto_order`` (or tesseract only) with ``auto``, else the one named."""
        if self.engine is OcrEngine.AUTO:
            return [e.value for e in (self.auto_order or OCR_LOCAL_ORDER)]
        return [self.engine.value]

    def may_send_pictures_out(self) -> bool:
        """True when a page may go to the vision model's provider (the capability then asks first)."""
        return OcrEngine.VISION.value in self.effective_order()
