"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.text.plugin` and its handlers are in
`pai.text.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.text.handlers import (
    DEFAULT_INSTRUCTION,
    MAX_INSTRUCTION,
    MAX_TEXT_CHARS,
    OUTPUT,
    SYSTEM,
    build_text_capabilities,
    summarize_text,
)
from pai.text.plugin import PLUGIN

__all__ = [
    "DEFAULT_INSTRUCTION",
    "MAX_INSTRUCTION",
    "MAX_TEXT_CHARS",
    "OUTPUT",
    "PLUGIN",
    "SYSTEM",
    "build_text_capabilities",
    "summarize_text",
]
