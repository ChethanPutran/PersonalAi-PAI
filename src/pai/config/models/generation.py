"""``generation:`` settings (pai.generation): images, speech audio and video made by a model. API keys are NOT here: they live
in .env (GENERATION__API_KEY for OpenAI-compatible services, GENERATION__GEMINI_API_KEY for Gemini; the matching LLM key is
reused only for that company's default endpoint). Each kind picks its own provider, so images can come from Gemini and video
from OpenAI. ``model`` / ``voice`` left empty use the provider's default.

``provider: auto`` (PAI-BIP-010 phase D) tries the kind's ``auto_order`` and fails over to the next provider on a
provider failure. Every generation provider is paid, so ``auto`` has NO default order: the admin must list the providers
that may be charged (an unset ``auto_order`` with ``auto`` is refused)."""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, Field, field_validator, model_validator

from .provider_order import (
    DEFAULT_COOLDOWN_SECONDS,
    MAX_COOLDOWN_SECONDS,
    MIN_COOLDOWN_SECONDS,
    check_auto_order,
    order_field_schema,
    provider_field_schema,
)


class GenProvider(StrEnum):
    OPENAI = "openai"  # any OpenAI-compatible service: images/generations, audio/speech, videos
    GEMINI = "gemini"  # Google: Imagen / Gemini image, Gemini speech, Veo
    AUTO = "auto"  # try auto_order, failing over to the next ready provider (PAI-BIP-010 phase D)


#: the real providers (every member but AUTO)
GEN_PROVIDERS: tuple[GenProvider, ...] = tuple(p for p in GenProvider if p is not GenProvider.AUTO)
#: the generation kinds, each with its own provider setting and its own failover chain
GEN_KINDS: tuple[str, ...] = ("image", "audio", "video")


def _family(kind: str) -> str:
    return f"generation.{kind}"


class _KindProvider(BaseModel):
    """The provider choice every generation kind shares: ``provider``, and ``auto_order`` for ``provider: auto``."""

    provider: GenProvider = GenProvider.OPENAI
    # Only with provider: auto. Tried in this order; only READY providers are used. Required with auto (no free
    # default: every provider here is paid). With auto, `model` / `voice` apply to the FIRST provider; a fallback
    # provider uses its own default model and voice.
    auto_order: list[GenProvider] | None = None

    _check_order = field_validator("auto_order")(check_auto_order)

    @model_validator(mode="after")
    def _auto_needs_order(self) -> Self:
        if self.provider is GenProvider.AUTO and not self.auto_order:
            raise ValueError(
                "provider: auto needs auto_order (every generation provider is paid, so there is no default order)"
            )
        return self

    def effective_order(self) -> list[str]:
        """The providers this kind uses: ``auto_order`` with ``auto``, else the one named."""
        if self.provider is GenProvider.AUTO and self.auto_order:
            return [p.value for p in self.auto_order]
        return [self.provider.value]


class ImageGenConfig(_KindProvider):
    enabled: bool = True
    provider: GenProvider = Field(default=GenProvider.OPENAI, json_schema_extra=provider_field_schema(_family("image")))
    auto_order: list[GenProvider] | None = Field(
        default=None, json_schema_extra=order_field_schema(_family("image"), [p.value for p in GEN_PROVIDERS])
    )
    model: str | None = None  # openai: gpt-image-1 | gemini: imagen-4.0-generate-001 (or gemini-2.5-flash-image)
    size: str = "1024x1024"  # Gemini takes the nearest aspect ratio
    cost_per_image_usd: float | None = Field(default=None, ge=0)  # null = not priced (counted, cost unknown)


class AudioGenConfig(_KindProvider):
    enabled: bool = True
    provider: GenProvider = Field(default=GenProvider.OPENAI, json_schema_extra=provider_field_schema(_family("audio")))
    auto_order: list[GenProvider] | None = Field(
        default=None, json_schema_extra=order_field_schema(_family("audio"), [p.value for p in GEN_PROVIDERS])
    )
    model: str | None = None  # openai: gpt-4o-mini-tts | gemini: gemini-2.5-flash-preview-tts
    voice: str | None = None  # openai: alloy | gemini: Kore
    format: str = Field(default="mp3", pattern="^(mp3|wav|opus|flac|aac)$")  # Gemini always answers WAV
    max_chars: int = Field(default=4000, ge=1, le=100_000)
    cost_per_1k_chars_usd: float | None = Field(default=None, ge=0)


class VideoGenConfig(_KindProvider):
    enabled: bool = True
    provider: GenProvider = Field(default=GenProvider.OPENAI, json_schema_extra=provider_field_schema(_family("video")))
    auto_order: list[GenProvider] | None = Field(
        default=None, json_schema_extra=order_field_schema(_family("video"), [p.value for p in GEN_PROVIDERS])
    )
    model: str | None = None  # openai: sora-2 | gemini: veo-3.0-generate-001
    size: str = "1280x720"
    seconds: int = Field(default=4, ge=1, le=60)
    max_seconds: int = Field(default=12, ge=1, le=60)
    poll_timeout_seconds: float = Field(default=600, gt=0, le=3600)  # how long one request may wait for the render
    cost_per_second_usd: float | None = Field(default=None, ge=0)


class GenerationConfig(BaseModel):
    base_url: str = "https://api.openai.com/v1"  # OpenAI-compatible endpoint
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    timeout_seconds: float = Field(default=120, gt=0, le=600)
    max_prompt_chars: int = Field(default=4000, ge=10, le=32_000)
    max_output_mb: int = Field(default=24, ge=1, le=24)  # the document store's own limit is 25 MB
    image: ImageGenConfig = Field(default_factory=ImageGenConfig)
    audio: AudioGenConfig = Field(default_factory=AudioGenConfig)
    video: VideoGenConfig = Field(default_factory=VideoGenConfig)
    # How long a provider that keeps failing (or answered 429 / refused the key) is skipped by a kind set to auto.
    auto_cooldown_seconds: float = Field(
        default=DEFAULT_COOLDOWN_SECONDS, ge=MIN_COOLDOWN_SECONDS, le=MAX_COOLDOWN_SECONDS
    )
