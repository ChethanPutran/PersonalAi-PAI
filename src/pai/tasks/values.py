"""What a task produced, described without the data itself (Phase 0 of docs/task-references-design.md).

`describe_output(output)` classifies any executor output (text, structured data, number, list, a file, raw bytes,
nothing) and returns an `OutputDescriptor`: kind, size, sha256, media type and a few shape hints. It NEVER contains
the value or a file's path, so it is safe to write to traces. Nothing consumes it for behaviour yet; later phases
build typed task-to-task references on the same classification.

Stdlib only, never raises.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, Dict, List, Optional

#: Shape a plugin returns for a file it produced; the device agent turns it into a handle in a later phase.
FILE_KEY = "_pai_file"
#: Outputs larger than this are described by size only (no hash): hashing must not slow a task down.
HASH_LIMIT_BYTES = 4 * 1024 * 1024
MAX_KEYS = 20


class ValueKind(StrEnum):
    TEXT = "text"
    JSON = "json"
    NUMBER = "number"
    BOOLEAN = "boolean"
    LIST = "list"
    FILE = "file"
    BINARY = "binary"   # raw bytes returned inline
    NONE = "none"


@dataclass(frozen=True)
class OutputDescriptor:
    kind: ValueKind
    size_bytes: int = 0
    sha256: Optional[str] = None        # None: empty, too large to hash, or the capability's output is sensitive
    media_type: Optional[str] = None
    name: Optional[str] = None          # files: base name only, never a path
    item_count: Optional[int] = None    # lists
    keys: Optional[List[str]] = None    # json objects: top-level key names (not values), bounded
    sensitive: bool = False             # capability output is declared sensitive: only the kind is reported

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        return {k: v for k, v in d.items() if v not in (None, False)}


def _digest(data: bytes) -> Optional[str]:
    if not data or len(data) > HASH_LIMIT_BYTES:
        return None
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _base_name(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    return value.replace("\\", "/").rsplit("/", 1)[-1][:255] or None


def describe_output(output: Any, *, sensitive: bool = False) -> OutputDescriptor:
    """Describe `output`. With `sensitive=True` (the capability declares its output private) only the kind is given."""
    try:
        return _describe(output, sensitive)
    except Exception:                                    # a description must never break a task or a trace
        return OutputDescriptor(kind=ValueKind.JSON, sensitive=sensitive)


def _describe(output: Any, sensitive: bool) -> OutputDescriptor:
    if output is None:
        return OutputDescriptor(kind=ValueKind.NONE)
    if hasattr(output, "model_dump"):                    # pydantic models are structured data
        output = output.model_dump(mode="json")

    if isinstance(output, bool):                         # before int: bool is an int in Python
        kind, data, extra = ValueKind.BOOLEAN, b"", {}
    elif isinstance(output, (int, float)):
        kind, data, extra = ValueKind.NUMBER, b"", {}
    elif isinstance(output, str):
        kind, data, extra = ValueKind.TEXT, output.encode("utf-8", "replace"), {"media_type": "text/plain"}
    elif isinstance(output, (bytes, bytearray, memoryview)):
        kind, data, extra = ValueKind.BINARY, bytes(output), {"media_type": "application/octet-stream"}
    elif isinstance(output, dict) and isinstance(output.get(FILE_KEY), dict):
        f = output[FILE_KEY]
        size = f.get("size_bytes") if isinstance(f.get("size_bytes"), int) and f["size_bytes"] >= 0 else 0
        sha = f.get("sha256") if isinstance(f.get("sha256"), str) and len(f["sha256"]) == 64 else None
        if sensitive:
            return OutputDescriptor(kind=ValueKind.FILE, sensitive=True)
        return OutputDescriptor(kind=ValueKind.FILE, size_bytes=size, sha256=sha,
                                media_type=f.get("media_type") if isinstance(f.get("media_type"), str) else None,
                                name=_base_name(f.get("name") or f.get("path")))
    elif isinstance(output, (list, tuple)):
        data = _json_bytes(list(output))
        kind, extra = ValueKind.LIST, {"item_count": len(output), "media_type": "application/json"}
    else:
        value = output if isinstance(output, dict) else {"value": repr(output)}
        data = _json_bytes(value)
        keys = sorted(str(k) for k in value)[:MAX_KEYS] if isinstance(output, dict) else None
        kind, extra = ValueKind.JSON, {"keys": keys, "media_type": "application/json"}

    if sensitive:                                        # nothing about the content: not even size or hash
        return OutputDescriptor(kind=kind, sensitive=True)
    size = len(data) if data else (len(str(output)) if kind in (ValueKind.NUMBER, ValueKind.BOOLEAN) else 0)
    return OutputDescriptor(kind=kind, size_bytes=size, sha256=_digest(data), **extra)
