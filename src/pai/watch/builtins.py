"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.watch.plugin` and its handlers are in
`pai.watch.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.watch.handlers import _resolve_device, build_watch_capabilities
from pai.watch.plugin import PLUGIN

__all__ = [
    "PLUGIN",
    "_resolve_device",
    "build_watch_capabilities",
]
