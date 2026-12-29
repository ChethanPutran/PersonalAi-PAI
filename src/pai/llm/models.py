"""Request, message, response and usage data classes shared by every LLM provider and the router."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from pai.common.enums.llm import LLMModel, LLMProviderName

IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 4


@dataclass(frozen=True)
class ImagePart:
    """One image sent with a user message (vision models only). The bytes are the file itself, never a path or URL."""

    media_type: str
    data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if self.media_type not in IMAGE_TYPES:
            raise ValueError(f"image type {self.media_type!r} is not supported (use one of {', '.join(IMAGE_TYPES)})")
        if not self.data:
            raise ValueError("image is empty")
        if len(self.data) > MAX_IMAGE_BYTES:
            raise ValueError(f"image is {len(self.data)} bytes (limit {MAX_IMAGE_BYTES})")

    def data_url(self) -> str:
        return f"data:{self.media_type};base64,{base64.b64encode(self.data).decode('ascii')}"

    def label(self) -> str:
        """What a trace shows instead of the picture."""
        return f"[image {self.media_type} {len(self.data)} bytes]"


@dataclass
class LLMMessage:
    """
    A single message in an LLM conversation.

    role:
        system | user | assistant | tool
    images:
        pictures that go with `content` (user messages only; the model must support vision)
    """

    role: str
    content: str
    images: list[ImagePart] = field(default_factory=list)

    def __post_init__(self) -> None:
        allowed_roles = {"system", "user", "assistant", "tool"}

        if self.role not in allowed_roles:
            raise ValueError(f"Invalid message role '{self.role}'. Expected one of {sorted(allowed_roles)}.")

        if not isinstance(self.content, str):
            raise TypeError("Message content must be a string.")

        if self.images:
            if self.role != "user":
                raise ValueError("Only user messages can carry images.")
            if len(self.images) > MAX_IMAGES_PER_MESSAGE:
                raise ValueError(f"At most {MAX_IMAGES_PER_MESSAGE} images per message.")


@dataclass
class LLMRequest:
    """
    Provider-independent LLM request.
    """

    messages: list[LLMMessage]

    model: LLMModel | None = None
    temperature: float = 0.7
    max_tokens: int | None = 1024

    provider: LLMProviderName | None = None

    # Estimated tokens per named part of the prompt (see pai.llm.breakdown); None = derive from message roles.
    breakdown: dict[str, int] | None = None

    # Optional provider-specific parameters.
    extra: dict[str, Any] = field(default_factory=dict)

    # A JSON Schema the answer must follow (constrained decoding). Provider independent: the router turns it into the
    # wire parameter only for a provider known to support it, and drops it (with one retry) if the server refuses it.
    json_schema: dict[str, Any] | None = None

    # Room the answer needs at least. A prompt that fits the window but leaves less than this is refused as too large
    # (PromptTooLarge) so the caller can shrink it, instead of being clamped to an answer that gets cut off.
    min_output_tokens: int | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("LLMRequest requires at least one message.")

        if not 0.0 <= self.temperature:
            raise ValueError("temperature must be >= 0.")

        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValueError("max_tokens must be greater than 0.")


@dataclass
class LLMUsage:
    """
    Normalized token usage information.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    # Cost (USD). `provider_cost_usd` is what the gateway itself reported (AIRouter/OpenRouter);
    # `cost_usd` is the final figure used for accounting and `cost_source` says where it came from
    # ("configured" = tokens x configured price per million, "provider", or None = unknown).
    provider_cost_usd: float | None = None
    cost_usd: float | None = None
    cost_source: str | None = None
    breakdown: dict[str, int] | None = (
        None  # prompt tokens per part (system_prompt, memory, history...); sums to prompt_tokens
    )
    reasoning_tokens: int | None = None  # hidden reasoning, as the server counted it (None = it did not say)
    recorded: bool = False  # set once the call has been added to the cost tracker (never twice)

    def __post_init__(self) -> None:
        self.prompt_tokens = max(0, self.prompt_tokens)
        self.completion_tokens = max(0, self.completion_tokens)

        if self.total_tokens <= 0:
            self.total_tokens = self.prompt_tokens + self.completion_tokens


@dataclass
class LLMStreamChunk:
    """One incremental piece of a streamed completion.

    ``delta`` is new text only (never the accumulated text). The last chunk carries
    ``finish_reason`` (and ``usage`` when the provider reports it).
    """

    delta: str = ""
    finish_reason: str | None = None
    usage: LLMUsage | None = None


@dataclass
class LLMResponse:
    """
    Provider-independent LLM response.
    """

    content: str
    provider: LLMProviderName
    model: LLMModel

    usage: LLMUsage | None = None

    finish_reason: str | None = None

    # Provider-specific metadata.
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.content, str):
            raise TypeError("LLMResponse.content must be a string.")
