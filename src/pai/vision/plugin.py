"""The `vision` family, declared (`image.describe`). Handlers: `pai.vision.handlers`."""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.vision.handlers import build_vision_capabilities

PLUGIN = BuiltinPlugin(
    id="vision",
    title="Vision",
    prefixes=("image.",),
    requires=("llm", "artifact_store"),
    build=lambda deps: build_vision_capabilities(
        deps["llm"], deps["artifact_store"], guard=deps.get("prompt_guard"), registry=deps.get("model_registry")
    ),
)
