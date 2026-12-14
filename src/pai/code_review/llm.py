"""The model, as the engine sees it: one method. ``HttpLLM`` talks to any OpenAI-compatible server with the standard library."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Protocol
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = frozenset({"http", "https"})


def require_http_url(url: str) -> str:
    """Return ``url`` if it is http(s); ``urlopen`` would also open ``file:`` and ``ftp:`` URLs, which a model endpoint never is."""
    if urlsplit(url).scheme not in _ALLOWED_SCHEMES:
        raise ValueError(f"model server URL must start with http:// or https://, got {url!r}")
    return url


class LLM(Protocol):
    async def complete(self, system: str, user: str, *, max_tokens: int) -> str: ...


class LLMError(RuntimeError):
    """A model call failed (network, HTTP error, empty reply). The engine retries, then counts it against the circuit breaker."""


class HttpLLM:
    """POST /chat/completions on an OpenAI-compatible server (vLLM, llama.cpp, Ollama's /v1, ...). Blocking call run in a thread."""

    def __init__(
        self, base_url: str, model: str, api_key: str = "", timeout: float = 600.0, temperature: float = 0.1
    ) -> None:
        self.url = require_http_url(base_url.rstrip("/") + "/chat/completions")
        self.model, self.key, self.timeout, self.temperature = model, api_key, timeout, temperature

    def _call(self, system: str, user: str, max_tokens: int) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "temperature": self.temperature,
                "max_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            }
        ).encode()
        req = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self.key}"} if self.key else {}),
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            raise LLMError(f"HTTP {exc.code} from the model server") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise LLMError(f"cannot reach the model server: {type(exc).__name__}") from exc
        try:
            return str(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("the model server sent an unexpected reply") from exc

    async def complete(self, system: str, user: str, *, max_tokens: int) -> str:
        return await asyncio.to_thread(self._call, system, user, max_tokens)
