"""When the tokens of one model call arrived: time to first token, reasoning, time between tokens, throughput."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

MIN_PIECES = 2  # an answer delivered in one piece says nothing about the pace of its tokens


@dataclass
class TokenTiming:
    """Marks arrivals of one call. The clock starts with the call, so retries before the first token count."""

    started: float = field(default_factory=time.perf_counter)
    first: float | None = None
    first_text: float | None = None
    last: float | None = None
    pieces: int = 0
    first_thinking: float | None = None
    text_chars: int = 0
    thinking_chars: int = 0

    def restart_pieces(self) -> None:
        """A new attempt: what an earlier, failed one delivered does not count."""
        self.first = self.first_text = self.first_thinking = self.last = None
        self.pieces = self.text_chars = self.thinking_chars = 0

    def mark(self, *, text_chars: int = 0, thinking_chars: int = 0) -> None:
        """A piece arrived: text of the answer, hidden reasoning, or both."""
        now = time.perf_counter()
        if self.first is None:
            self.first = now
        if self.first_text is None and text_chars:
            self.first_text = now
        if self.first_thinking is None and thinking_chars:
            self.first_thinking = now
        self.last = now
        self.pieces += 1
        self.text_chars += text_chars
        self.thinking_chars += thinking_chars

    def _reasoning(self, completion_tokens: int | None, counted: int | None) -> dict[str, float | bool]:
        out: dict[str, float | bool] = {}
        if self.first_thinking is not None:
            # Until the answer began; a model cut off while thinking never got there.
            until = self.first_text if self.first_text is not None else self.last
            out["reasoning_ms"] = round(max(0.0, (until or 0.0) - self.first_thinking) * 1000, 1)
        if counted or (counted is not None and not self.thinking_chars):
            out["reasoning_tokens"] = counted
        elif self.thinking_chars and completion_tokens:
            # The server sent the reasoning but no count of its own: its share of what was written.
            share = self.thinking_chars / (self.thinking_chars + self.text_chars)
            out["reasoning_tokens"] = round(completion_tokens * share)
            out["reasoning_tokens_estimated"] = True
        return out

    def attributes(
        self, completion_tokens: int | None, duration_ms: float | None, reasoning_tokens: int | None = None
    ) -> dict[str, float | bool]:
        """What the trace records; a figure that cannot be known is left out.

        ``ttft_ms``: until the first token, thinking included. ``first_text_ms``: until the first token of the answer,
        only when the model thought first. ``avg_token_ms``: average time between two tokens once they come.
        ``tokens_per_second``: output tokens over the WHOLE call, waiting included. ``reasoning_ms``: how long hidden
        reasoning arrived. ``reasoning_tokens``: the server's own count (``reasoning_tokens``), else an estimate, marked."""
        out = self._reasoning(completion_tokens, reasoning_tokens)
        if self.first is not None:
            out["ttft_ms"] = round((self.first - self.started) * 1000, 1)
            if self.first_text is not None and self.first_text > self.first:
                out["first_text_ms"] = round((self.first_text - self.started) * 1000, 1)
        if not completion_tokens:
            return out
        if self.pieces >= MIN_PIECES and completion_tokens > 1 and self.first is not None and self.last is not None:
            out["avg_token_ms"] = round((self.last - self.first) * 1000 / (completion_tokens - 1), 2)
        if duration_ms:
            out["tokens_per_second"] = round(completion_tokens / (duration_ms / 1000), 1)
        return out
