"""What the real registry and the built-in snapshot say about each capability (read-only, no model, no server).

Offline checks of the tier definitions and the fake executors use it: which capability ids exist, their parameters,
their declared result shape and whether they ask the user first. The latest version of every plugin is read, as the
live harness does.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from tests.planning.live import harness

BUILTIN_CATALOG = Path(harness.__file__).with_name("builtin_catalog.json")
PLUGINS_DIR = harness.ROOT / "plugin_registry" / "plugins"


@dataclass(frozen=True)
class CapabilityInfo:
    """One capability as the planner sees it."""

    id: str
    parameters: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] | None = None
    asks_first: bool = False
    builtin: bool = False
    description: str = ""


def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(p) if p.isdigit() else 0 for p in name.split("."))


@lru_cache(maxsize=1)
def capabilities() -> dict[str, CapabilityInfo]:
    """Every capability id of the built-ins and of the latest version of each device plugin."""
    found: dict[str, CapabilityInfo] = {}
    data = json.loads(BUILTIN_CATALOG.read_text())
    for cap_id, entry in data["capabilities"].items():
        meta = data["meta"].get(cap_id, {})
        found[cap_id] = CapabilityInfo(
            id=cap_id,
            parameters=entry.get("parameters") or {},
            output=entry.get("output"),
            asks_first=bool(meta.get("requires_confirmation")),
            builtin=True,
            description=str(entry.get("description") or ""),
        )
    for plugin_dir in sorted(p for p in PLUGINS_DIR.iterdir() if p.is_dir()):
        versions = sorted((v for v in plugin_dir.iterdir() if v.is_dir()), key=lambda v: _version_key(v.name))
        if not versions:
            continue
        for manifest in sorted(versions[-1].glob("*/manifest.json")):
            for cap in json.loads(manifest.read_text()).get("capabilities", []):
                found[cap["id"]] = CapabilityInfo(
                    id=cap["id"],
                    parameters=cap.get("parameters") or cap.get("inputSchema") or {},
                    output=cap.get("outputSchema"),
                    asks_first=bool(cap.get("requireConfirmation")),
                    description=str(cap.get("description") or ""),
                )
    found["chat.reply"] = CapabilityInfo(id="chat.reply", builtin=True)
    found["chat.ask"] = CapabilityInfo(id="chat.ask", builtin=True)
    return found


def synthesize(schema: dict[str, Any] | None, depth: int = 0) -> Any:
    """A small value that fits a JSON schema (strings "x", numbers 1, two items per array): a stand-in output."""
    if not isinstance(schema, dict) or depth > 6:
        return "x"
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {k: synthesize(v, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if kind == "array":
        return [synthesize(schema.get("items"), depth + 1) for _ in range(2)]
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.5
    if kind == "boolean":
        return True
    return "x"
