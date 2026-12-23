"""What PAI offers of a server's tools: the connector file's rules laid over the server's schema.

Names, types and which parameters are required come from the server. Every text a model could read comes from the
connector file, so a server cannot slip an instruction into a prompt by describing itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from loguru import logger

from pai.integrations.catalog import ConnectorSpec, ToolRule
from pai.integrations.client import ServerTool

_PLAIN = frozenset({"type", "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength", "format"})
_MAX_ENUM = 50
_MAX_ENUM_CHARS = 64  # a value longer than this is a text, not a choice
_MAX_DEPTH = 6


def _shape(schema: Any, depth: int = 0) -> dict[str, Any]:
    """The types and limits of a schema without any of its texts. What is not understood is left open."""
    if not isinstance(schema, Mapping) or depth > _MAX_DEPTH:
        return {}
    out: dict[str, Any] = {k: v for k, v in schema.items() if k in _PLAIN}
    enum = schema.get("enum")
    if isinstance(enum, list) and len(enum) <= _MAX_ENUM and all(len(str(v)) <= _MAX_ENUM_CHARS for v in enum):
        out["enum"] = enum
    if "items" in schema:
        out["items"] = _shape(schema["items"], depth + 1)
    if isinstance(schema.get("properties"), Mapping):
        out["properties"] = {str(k): _shape(v, depth + 1) for k, v in schema["properties"].items()}
        if isinstance(schema.get("required"), list):
            out["required"] = [str(r) for r in schema["required"]]
    if isinstance(schema.get("anyOf"), list):
        out["anyOf"] = [_shape(v, depth + 1) for v in schema["anyOf"]]
    return out


def _definition(rule: ToolRule, tool: ServerTool) -> dict[str, Any] | None:
    """The parameter schema PAI offers for one tool; None when it could never be called."""
    server = tool.input_schema.get("properties") or {}
    required = [str(name) for name in tool.input_schema.get("required") or []]
    if set(required) - set(rule.parameters):
        return None
    properties = {
        name: {**_shape(server[name]), "description": text} for name, text in rule.parameters.items() if name in server
    }
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def offered_tools(spec: ConnectorSpec, server: Mapping[str, ServerTool]) -> dict[str, dict[str, Any]]:
    """Tool name -> parameter schema for every tool that is both in the connector file and on the server."""
    out: dict[str, dict[str, Any]] = {}
    for name, rule in spec.tools.items():
        theirs = server.get(spec.server_name(name))
        definition = _definition(rule, theirs) if theirs is not None else None
        if definition is None:
            reason = (
                "needs a parameter its connector file does not know" if theirs is not None else "is not on the server"
            )
            logger.warning("Integrations: {} left out, it {}", spec.capability_id(name), reason)
            continue
        out[name] = definition
    return out
