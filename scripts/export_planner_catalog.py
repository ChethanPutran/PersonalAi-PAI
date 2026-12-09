"""Export the backend's built-in capabilities (id, description, parameter schema, output shape) for the live planner tests.

The live tests (tests/planning/live) show the planning model the SAME capability list the server shows it. Plugin
capabilities come from the manifests in plugin_registry/; the built-ins only exist once the app context is built, so
they are snapshotted here. Re-run after adding or changing a built-in capability:

    mkdir -p /tmp/pai-snap/data && cp -r config prompts plugin_registry /tmp/pai-snap/ \
      && (cd /tmp/pai-snap && PYTHONPATH=<repo>/src <repo>/.venv/bin/python <repo>/scripts/export_planner_catalog.py \
          <repo>/tests/planning/live/builtin_catalog.json)

It must run in a scratch copy (the app context opens its data folders relative to the current directory), never in
the folder the live server uses.
"""
from __future__ import annotations

import json
import sys


def main(out_path: str) -> None:
    from pai.app_context import create_app_context
    from pai.config.loader import load_config

    ctx = create_app_context(load_config())
    registry = ctx.orchestrator.capability_router.builtin_registry
    caps = registry.describe_with_schema()
    for entry in caps.values():
        entry.pop("targets", None)                 # the live tests supply their own device layout
    meta = {c.id: {"plugin_id": c.plugin_id, "requires_confirmation": c.requires_confirmation} for c in registry.list_all()}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"capabilities": caps, "meta": meta}, fh, indent=1, sort_keys=True, default=str)
    print(f"{len(caps)} built-in capabilities -> {out_path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "builtin_catalog.json")
