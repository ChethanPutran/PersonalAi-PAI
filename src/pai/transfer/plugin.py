"""The `transfer` and `artifact` families, declared (one factory, two families). Handlers: `pai.transfer.handlers`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.transfer.handlers import build_transfer_capabilities


def _only(prefix: str) -> Callable[[Mapping[str, Any]], list[BuiltinCapability]]:
    def build(deps: Mapping[str, Any]) -> list[BuiltinCapability]:
        return [
            c
            for c in build_transfer_capabilities(deps["transfer_service"], deps.get("artifact_store"))
            if c.id.startswith(prefix)
        ]

    return build


# Two families from one factory: moving files between devices, and files the server holds for tasks.
TRANSFER_PLUGIN = BuiltinPlugin(
    id="transfer",
    title="File transfer",
    summaries={"transfer": "Send files between the user's devices and the server, and check or cancel a transfer"},
    requires=("transfer_service",),
    build=_only("transfer."),
    keywords="transfer send move copy file files share deliver upload download sync phone laptop desktop server device model checkpoint log from to between",
)
ARTIFACT_PLUGIN = BuiltinPlugin(
    id="artifact",
    title="Server-held files",
    summaries={
        "artifact": "Create a text file on the server (a report, script or list) that later steps can send to a device",
    },
    requires=("transfer_service", "artifact_store"),
    build=_only("artifact."),
    keywords="create make write generate compose draft report summary summarize notes text file save produce",
)
