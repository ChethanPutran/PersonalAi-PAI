"""Token budget: a prompt plus the output it asks for must fit the model's context window (design PAI-LLM-009).

`LLMRouter` calls `ContextGuard.check` before every provider call: it clamps `max_tokens` to what is left after the
prompt, or raises `PromptTooLarge` when the prompt alone does not fit. A window that is not known (not in
`llm_context.windows`, not in models.yaml) means no check at all, which is what happened before this module existed.

Token counts are an ESTIMATE (~4 characters per token) scaled by what the provider really reported on earlier calls of
the same model, plus a safety margin. Nothing here is exact; it keeps requests from being sent that cannot succeed.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pai.llm.breakdown import estimate_tokens
from pai.llm.provider import LLMProviderError

IMAGE_TOKENS = 1000  # flat allowance per picture until the vision path reports real counts
MESSAGE_OVERHEAD = 4  # role / separators per message
CALIBRATION_CALLS = 20
CALIBRATION_BOUNDS = (0.8, 1.5)
OUTPUT_CAP = "output_cap"  # the model hit max_tokens
CONTEXT_FULL = "context_full"  # the model ran out of window


class PromptTooLarge(LLMProviderError):
    """The prompt leaves no room for an answer in the model's context window. Never retried: the caller must shrink it."""

    def __init__(
        self, route: str, model: str, window: int, prompt_tokens: int, over_by: int, min_output: int = 256
    ) -> None:
        self.route, self.model, self.window = route, model, window
        self.min_output = min_output  # the room for the answer that ``over_by`` is measured against
        self.prompt_tokens, self.over_by = prompt_tokens, over_by
        super().__init__(
            f"Prompt too large for the model's context window: about {prompt_tokens} prompt tokens, window {window} "
            f"({model}, route {route}); about {over_by} tokens must go. Shorten the request or raise the window "
            f"(llm_context.windows / the model server's max length)."
        )


class ContextFull(LLMProviderError):
    """The model stopped because the context window was full (not because max_tokens was too small)."""


@dataclass(frozen=True)
class TokenBudget:
    window: int
    prompt_tokens: int
    margin: int
    requested: int | None

    @property
    def available(self) -> int:
        return self.window - self.prompt_tokens - self.margin


def estimate_request_tokens(messages: Iterable[Any]) -> int:
    total = 0
    for m in messages:
        total += estimate_tokens(getattr(m, "content", "")) + MESSAGE_OVERHEAD
        total += IMAGE_TOKENS * len(getattr(m, "images", None) or ())
    return total


class ContextGuard:
    """Per-router: window lookup, estimate calibration, clamp or refuse."""

    def __init__(self) -> None:
        self.enforce = True
        self.margin_tokens = 256
        self.min_output_tokens = 256
        self._overrides: dict[str, int] = {}
        self._registry: dict[str, int] = {}
        self._ratios: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    # ── configuration ────────────────────────────────────────────────
    def configure(self, cfg: Any, registry_windows: Mapping[str, int] | None = None) -> None:
        self.enforce = bool(getattr(cfg, "enforce", True))
        self.margin_tokens = int(getattr(cfg, "margin_tokens", 256))
        self.min_output_tokens = int(getattr(cfg, "min_output_tokens", 256))
        self._overrides = {str(k): int(v) for k, v in (getattr(cfg, "windows", None) or {}).items() if int(v) > 0}
        self._registry = {str(k): int(v) for k, v in (registry_windows or {}).items() if v and int(v) > 0}

    def window_for(self, model: str) -> int | None:
        """Override first, then models.yaml, else unknown (None = never checked)."""
        return self._overrides.get(model) or self._registry.get(model)

    # ── estimate calibration ─────────────────────────────────────────
    def _scale(self, model: str) -> float:
        with self._lock:
            ratios = self._ratios.get(model)
            if not ratios:
                return 1.0
            avg = sum(ratios) / len(ratios)
        lo, hi = CALIBRATION_BOUNDS
        return min(hi, max(lo, avg))

    def record_usage(self, model: str, estimated: int, reported_prompt_tokens: int | None) -> None:
        """Learn how far the estimate is from the provider's count (only plain, positive numbers count)."""
        if not estimated or not reported_prompt_tokens or reported_prompt_tokens <= 0:
            return
        with self._lock:
            self._ratios.setdefault(model, deque(maxlen=CALIBRATION_CALLS)).append(reported_prompt_tokens / estimated)

    # ── the check ────────────────────────────────────────────────────
    def budget(self, model: str, messages: Iterable[Any], requested: int | None) -> TokenBudget | None:
        window = self.window_for(model)
        if window is None:
            return None
        raw = estimate_request_tokens(messages)
        est = int(raw * self._scale(model)) + 1
        margin = max(self.margin_tokens, int(window * 0.03))
        return TokenBudget(window=window, prompt_tokens=est, margin=margin, requested=requested)

    def check(
        self, route: str, model: str, messages: Iterable[Any], requested: int | None, min_output: int | None = None
    ) -> tuple[TokenBudget | None, dict[str, Any]]:
        """Returns (budget, trace attributes). May lower the request through the returned `clamp_to` attribute
        (the router applies it); raises PromptTooLarge when enforcing and nothing useful fits."""
        b = self.budget(model, messages, requested)
        if b is None:
            return None, {}
        attrs: dict[str, Any] = {
            "ctx_window": b.window,
            "ctx_prompt_est": b.prompt_tokens,
            "ctx_available": b.available,
            "ctx_enforced": self.enforce,
        }
        # A caller that knows how much room its answer needs (a plan) says so: a prompt that technically fits but
        # leaves less than that is refused too, so the caller shrinks it instead of getting a cut-off answer (ISS-0212).
        needed = max(self.min_output_tokens, min_output or 0)
        if b.available < needed:
            over_by = needed - b.available
            attrs["ctx_result"] = "too_large"
            attrs["ctx_over_by"] = over_by
            if self.enforce:
                raise PromptTooLarge(route, model, b.window, b.prompt_tokens, over_by, needed)
            return b, attrs
        if requested is not None and requested > b.available:
            attrs["ctx_result"] = "clamped"
            attrs["ctx_clamped_from"] = requested
            attrs["clamp_to"] = b.available
            return b, attrs
        attrs["ctx_result"] = "ok"
        return b, attrs

    @staticmethod
    def classify_length(window: int | None, prompt_tokens: int | None, completion_tokens: int | None) -> str:
        """Why did the model stop with finish_reason 'length'? Window full (prompt + completion at the window) or its own cap."""
        if window and prompt_tokens and completion_tokens is not None:
            slack = max(8, int(window * 0.005))
            if prompt_tokens + completion_tokens >= window - slack:
                return CONTEXT_FULL
        return OUTPUT_CAP
