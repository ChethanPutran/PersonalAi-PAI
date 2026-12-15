"""Deprecated import path (PAI-BIP-009): the declaration moved to `pai.dataops.plugin`, the handlers to
`pai.dataops.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.dataops.handlers import (
    FORMAT_OUTPUT,
    FORMAT_PARAMETERS,
    SELECT_OUTPUT,
    SELECT_PARAMETERS,
    build_dataops_capabilities,
)
from pai.dataops.plugin import PLUGIN

__all__ = [
    "FORMAT_OUTPUT",
    "FORMAT_PARAMETERS",
    "PLUGIN",
    "SELECT_OUTPUT",
    "SELECT_PARAMETERS",
    "build_dataops_capabilities",
]
