"""``generation:`` settings (pai.generation): images, speech audio and video made by a model. API keys are NOT here: they live
in .env (GENERATION__API_KEY for OpenAI-compatible services, GENERATION__GEMINI_API_KEY for Gemini; the matching LLM key is
reused only for that company's default endpoint). Each kind picks its own provider, so images can come from Gemini and video
from OpenAI. ``model`` / ``voice`` left empty use the provider's default."""
from enum import StrEnum
from typing import Optional

from pydantic import BaseModel, Field


class GenProvider(StrEnum):
    OPENAI = "openai"      # any OpenAI-compatible service: images/generations, audio/speech, videos
    GEMINI = "gemini"      # Google: Imagen / Gemini image, Gemini speech, Veo


class ImageGenConfig(BaseModel):
    enabled: bool = True
    provider: GenProvider = GenProvider.OPENAI
    model: Optional[str] = None                       # openai: gpt-image-1 | gemini: imagen-4.0-generate-001 (or gemini-2.5-flash-image)
    size: str = "1024x1024"                           # Gemini takes the nearest aspect ratio
    cost_per_image_usd: Optional[float] = Field(default=None, ge=0)       # null = not priced (counted, cost unknown)


class AudioGenConfig(BaseModel):
    enabled: bool = True
    provider: GenProvider = GenProvider.OPENAI
    model: Optional[str] = None                       # openai: gpt-4o-mini-tts | gemini: gemini-2.5-flash-preview-tts
    voice: Optional[str] = None                       # openai: alloy | gemini: Kore
    format: str = Field(default="mp3", pattern="^(mp3|wav|opus|flac|aac)$")      # Gemini always answers WAV
    max_chars: int = Field(default=4000, ge=1, le=100_000)
    cost_per_1k_chars_usd: Optional[float] = Field(default=None, ge=0)


class VideoGenConfig(BaseModel):
    enabled: bool = True
    provider: GenProvider = GenProvider.OPENAI
    model: Optional[str] = None                       # openai: sora-2 | gemini: veo-3.0-generate-001
    size: str = "1280x720"
    seconds: int = Field(default=4, ge=1, le=60)
    max_seconds: int = Field(default=12, ge=1, le=60)
    poll_timeout_seconds: float = Field(default=600, gt=0, le=3600)      # how long one request may wait for the render
    cost_per_second_usd: Optional[float] = Field(default=None, ge=0)


class GenerationConfig(BaseModel):
    base_url: str = "https://api.openai.com/v1"                              # OpenAI-compatible endpoint
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    timeout_seconds: float = Field(default=120, gt=0, le=600)
    max_prompt_chars: int = Field(default=4000, ge=10, le=32_000)
    max_output_mb: int = Field(default=24, ge=1, le=24)          # the document store's own limit is 25 MB
    image: ImageGenConfig = Field(default_factory=ImageGenConfig)
    audio: AudioGenConfig = Field(default_factory=AudioGenConfig)
    video: VideoGenConfig = Field(default_factory=VideoGenConfig)
