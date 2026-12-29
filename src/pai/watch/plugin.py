"""The `watch` family, declared (`watch.*`, never an agent tool). Handlers: `pai.watch.handlers`."""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.watch.handlers import build_watch_capabilities

PLUGIN = BuiltinPlugin(
    id="watch",
    title="Watchers",
    summaries={
        "watch": "Watch a running job (training, build, download) on a device, say how it is going and notify when it ends or fails",
    },
    requires=("watch_service",),
    # No trusted_output (ISS-0081): a sample carries text read from a watched log (`matched`, `progress`, `detail`),
    # which whoever writes that log controls, so every watch.* result stays untrusted for `$ref` taint.
    keywords="watch monitor keep eye training train finish finished finishes crash crashed fail failed breaks stuck stalled progress status running job build download model notify tell alert inform log process",
    build=lambda deps: build_watch_capabilities(deps["watch_service"]),
)
