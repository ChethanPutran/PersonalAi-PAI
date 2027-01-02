"""The `situation` family, declared (`situation.get`). Handlers: `pai.situation.handlers`."""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.situation.handlers import build_situation_capabilities

PLUGIN = BuiltinPlugin(
    id="situation",
    title="Situation",
    summaries={
        "situation": "What is going on right now: anything wrong, waiting for the user, running, failed or due",
    },
    requires=("situation",),
    keywords="wrong going happening status missed overview attention waiting running failed",
    build=lambda deps: build_situation_capabilities(deps["situation"]),
)
