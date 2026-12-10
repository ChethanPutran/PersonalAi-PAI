"""``ocr:`` settings (pai.documents.ocr). Read text from images and scanned PDFs. Changing the engine needs a restart
(the vision engine asks first, the tesseract engine does not)."""
from enum import StrEnum

from pydantic import BaseModel, Field


class OcrEngine(StrEnum):
    TESSERACT = "tesseract"   # local: the `tesseract` program on the server (apt install tesseract-ocr), nothing leaves the server
    VISION = "vision"         # the vision model (llm_routes.vision): better on handwriting and layouts, the picture leaves the server


class OcrConfig(BaseModel):
    engine: OcrEngine = OcrEngine.TESSERACT
    languages: str = Field(default="eng", pattern=r"^[a-z]{3}(_[a-z]+)?(\+[a-z]{3}(_[a-z]+)?){0,3}$")   # tesseract codes: eng, eng+hin
    tesseract_cmd: str = "tesseract"
    max_pages: int = Field(default=20, ge=1, le=200)            # pages read by one request
    timeout_seconds: float = Field(default=90, gt=0, le=600)    # per page
    max_image_mb: int = Field(default=10, ge=1, le=25)
    min_text_chars: int = Field(default=25, ge=1)               # a PDF page with at least this much text is not OCR'd
