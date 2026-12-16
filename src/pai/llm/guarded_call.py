"""One way to ask a model about UNTRUSTED data (a web page, a file, a picture) from a built-in tool.

The data goes between `<<<BEGIN_<TAG>>>>` / `<<<END_<TAG>>>>` markers after any copy of those markers inside it is
escaped, is cut to a limit, and the answer is passed through the response guard (an empty answer is never sent to it:
it would come back as a canned reply). `text.summarize`, `document.summarize`/`document.ask` and `image.describe` use it,
so a new tool of this kind is a system prompt, a heading and a call.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pai.common.enums.llm import LLMRouteName
from pai.llm.models import ImagePart, LLMMessage, LLMRequest


@dataclass(frozen=True)
class GuardedAnswer:
    text: str
    truncated: bool
    response: Any


def fence(data: str, tag: str, *, limit: int | None = None) -> tuple[str, bool]:
    """`data` cut to `limit` characters with its own boundary markers neutralised. Returns (text, was_cut)."""
    cut = limit is not None and len(data) > limit
    body = data[:limit] if limit is not None else data
    return body.replace(f"<<<BEGIN_{tag}>>>", f"<<<BEGIN_{tag}_ESCAPED>>>").replace(
        f"<<<END_{tag}>>>", f"<<<END_{tag}_ESCAPED>>>"
    ), cut


async def ask_about_untrusted(
    llm: Any,
    guard: Any,
    *,
    system: str,
    heading: str,
    instruction: str,
    tag: str = "",
    data: str | None = None,
    limit: int | None = None,
    images: list[ImagePart] | None = None,
    route: LLMRouteName,
    temperature: float = 0.2,
    max_tokens: int = 700,
    escaped: bool = False,
) -> GuardedAnswer:
    """Ask `llm` `instruction` about `data` (fenced) and/or `images`; the answer is sanitized by `guard`.

    `heading` is the word in front of the instruction ("Instruction", "Question"); with no `data` the instruction is the
    whole user message (pictures only). `escaped=True` means the caller already fenced `data`."""
    cut = False
    content = instruction if data is None else f"{heading}: {instruction}"
    if data is not None:
        body = data if escaped else None
        if body is None:
            body, cut = fence(data, tag, limit=limit)
        content = f"{content}\n\n<<<BEGIN_{tag}>>>\n{body}\n<<<END_{tag}>>>"
    user = LLMMessage(role="user", content=content, **({"images": images} if images else {}))
    response = await llm.generate_request(
        LLMRequest(
            messages=[LLMMessage(role="system", content=system), user], temperature=temperature, max_tokens=max_tokens
        ),
        route=route,
    )
    text = (response.content or "").strip()
    if guard is not None and text:
        text = guard.sanitize_response(raw_text=text).clean_text
    return GuardedAnswer(text=text, truncated=cut, response=response)


__all__ = ["GuardedAnswer", "ask_about_untrusted", "fence"]
