"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.vision.plugin` and its handlers are in
`pai.vision.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.vision.handlers import MAX_QUESTION, OUTPUT, ROUTE, SYSTEM, build_vision_capabilities
from pai.vision.plugin import PLUGIN

__all__ = [
    "MAX_QUESTION",
    "OUTPUT",
    "PLUGIN",
    "ROUTE",
    "SYSTEM",
    "build_vision_capabilities",
]
