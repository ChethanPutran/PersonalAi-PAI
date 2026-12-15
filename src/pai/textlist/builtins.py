"""Deprecated import path (PAI-BIP-009): `text.render_list` moved into `pai.dataops` (declaration in
`pai.dataops.plugin` as `RENDER_PLUGIN`, handler in `pai.dataops.handlers`). Kept for one release; removed in the next
cleanup."""

from pai.dataops.handlers import RENDER_OUTPUT as OUTPUT
from pai.dataops.handlers import RENDER_PARAMETERS as PARAMETERS
from pai.dataops.handlers import build_render_capabilities
from pai.dataops.plugin import RENDER_PLUGIN as PLUGIN

__all__ = ["OUTPUT", "PARAMETERS", "PLUGIN", "build_render_capabilities"]
