"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.transfer.plugin` and its handlers are in
`pai.transfer.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.transfer.handlers import build_transfer_capabilities
from pai.transfer.plugin import ARTIFACT_PLUGIN, TRANSFER_PLUGIN

__all__ = [
    "ARTIFACT_PLUGIN",
    "TRANSFER_PLUGIN",
    "build_transfer_capabilities",
]
