"""The `text` family, declared (`text.summarize`; it calls a model). Handlers: `pai.text.handlers`."""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.text.handlers import build_text_capabilities

PLUGIN = BuiltinPlugin(
    id="text",
    title="Text",
    requires=("llm",),
    build=lambda deps: build_text_capabilities(deps["llm"], guard=deps.get("prompt_guard")),
)
