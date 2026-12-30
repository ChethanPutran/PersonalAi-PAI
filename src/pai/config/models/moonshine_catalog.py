"""The Moonshine speech models and voices PAI offers: what each needs, where it is and the SHA-256 it must have.

Read from ``moonshine_catalog.json`` (written by ``scripts/generate_moonshine_catalog.py``). Used by the server's
``moonshine`` speech-to-text engine. Pure data: nothing here downloads a file or imports the voice runtime.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

_CATALOG_FILE = Path(__file__).with_name("moonshine_catalog.json")


class _Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CatalogFile(_Value):
    """One file to download. Packs of the same engine share files, so a file is kept once under its name."""

    url: str = Field(pattern=r"^https://download\.moonshine\.ai/")
    size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ListeningModel(_Value):
    """A streaming speech-to-text model for one language."""

    id: str
    label: str
    language: str
    arch: int  # the library's model architecture number
    files: list[str]


class SpeakingVoice(_Value):
    """A text-to-speech voice; its id is the library's voice name (``kokoro_af_heart``)."""

    id: str
    label: str
    language: str
    files: list[str]


class MoonshineCatalog(_Value):
    """Everything on offer. ``files`` maps a file's name (its path below the models folder) to where it comes from."""

    library_version: str
    listening: list[ListeningModel]
    speaking: list[SpeakingVoice]
    files: dict[str, CatalogFile]

    def listening_model(self, model_id: str) -> ListeningModel | None:
        """The speech-to-text model with this id, or None."""
        return next((m for m in self.listening if m.id == model_id), None)

    def size_of(self, names: list[str]) -> int:
        """Bytes to download for these files when none of them is there yet."""
        return sum(self.files[name].size for name in names)


@lru_cache(maxsize=1)
def moonshine_catalog() -> MoonshineCatalog:
    """The catalogue shipped with this version of PAI."""
    return MoonshineCatalog.model_validate_json(_CATALOG_FILE.read_bytes())


def moonshine_model_choices() -> list[dict[str, str]]:
    """``[{"value": "medium-streaming-en", "label": "English, medium (270 MB)"}, ...]``."""
    catalog = moonshine_catalog()
    return [
        {"value": m.id, "label": f"{m.label} ({round(catalog.size_of(m.files) / 1e6)} MB)"} for m in catalog.listening
    ]
