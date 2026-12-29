"""When the tokens of one model call arrived: time to first token, time between tokens, throughput."""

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

    def restart_pieces(self) -> None:
        """A new attempt: what an earlier, failed one delivered does not count."""
        self.first = self.first_text = self.last = None
        self.pieces = 0

    def mark(self, *, thinking: bool = False) -> None:
        """A piece of the answer arrived (``thinking``: hidden reasoning, not text of the answer)."""
        now = time.perf_counter()
        if self.first is None:
            self.first = now
        if self.first_text is None and not thinking:
            self.first_text = now
        self.last = now
        self.pieces += 1

    def attributes(self, completion_tokens: int | None, duration_ms: float | None) -> dict[str, float]:
        """What the trace records; a figure that cannot be known is left out.

        ``ttft_ms``: until the first token, thinking included. ``first_text_ms``: until the first token of the answer,
        only when the model thought first. ``avg_token_ms``: average time between two tokens once they come.
        ``tokens_per_second``: output tokens over the WHOLE call, waiting included."""
        out: dict[str, float] = {}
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
