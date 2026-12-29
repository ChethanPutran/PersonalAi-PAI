"""The pure-code plan tools, declared: `data_ops` (`data.select`, `text.format`) and `text_render` (`text.render_list`).

The ONE place these families are declared (PAI-BIP-009). They need nothing from the application, call no model and do
no I/O; the handlers and their schemas are in `pai.dataops.handlers`.
"""

from __future__ import annotations

from pai.dataops.format import FORMAT_ID
from pai.dataops.handlers import build_dataops_capabilities, build_render_capabilities
from pai.dataops.select import SELECT_ID
from pai.orchestration.builtin_plugins import BuiltinPlugin

PLUGIN = BuiltinPlugin(
    id="data_ops",
    title="Plan data operations",
    summaries={
        "data": "Filter, sort or pick items out of a list an earlier step returned (the largest, the newest, the first 3)",
    },
    prefixes=(SELECT_ID, FORMAT_ID),
    build=lambda deps: build_dataops_capabilities(),
)

RENDER_PLUGIN = BuiltinPlugin(
    id="text_render",
    title="Text lists",
    prefixes=("text.render_list",),
    build=lambda deps: build_render_capabilities(),
)
