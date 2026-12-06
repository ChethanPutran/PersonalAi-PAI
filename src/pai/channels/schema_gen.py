"""Builds ``schema/channels.schema.json``: one JSON Schema for every frame, shared by the server, the device and the
app so none of them keeps a hand-written copy (design section 10, "canonical schema").

    .venv/bin/python -m pai.channels.schema_gen --write     # regenerate after changing models.py or descriptor.py
    .venv/bin/python -m pai.channels.schema_gen --check     # exit 1 if the committed file is stale (CI / tests)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

from pydantic import TypeAdapter

from .descriptor import KindDescriptor
from .models import PROTOCOL_VERSION, DeviceFrame, ServerToDeviceFrame, SubscriberFrame

SCHEMA_PATH = Path(__file__).parent / "schema" / "channels.schema.json"
FIXTURES_DIR = Path(__file__).parent / "schema" / "fixtures"


def build_schema() -> Dict[str, Any]:
    families = {
        "device": TypeAdapter(DeviceFrame).json_schema(ref_template="#/$defs/{model}"),
        "server_to_device": TypeAdapter(ServerToDeviceFrame).json_schema(ref_template="#/$defs/{model}"),
        "subscriber": TypeAdapter(SubscriberFrame).json_schema(ref_template="#/$defs/{model}"),
    }
    defs: Dict[str, Any] = {}
    out_families: Dict[str, Any] = {}
    for name, schema in families.items():
        defs.update(schema.pop("$defs", {}))
        out_families[name] = schema
    descriptor = KindDescriptor.model_json_schema(ref_template="#/$defs/{model}")
    defs.update(descriptor.pop("$defs", {}))
    defs["KindDescriptor"] = descriptor
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://pai.local/schemas/channels.schema.json",
        "title": "PAI channels wire protocol",
        "x-protocol-version": PROTOCOL_VERSION,
        "families": out_families,
        "$defs": defs,
    }


def render() -> str:
    return json.dumps(build_schema(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if "--write" in argv:
        SCHEMA_PATH.write_text(text)
        print(f"wrote {SCHEMA_PATH}")
        return 0
    if "--check" in argv:
        if not SCHEMA_PATH.exists() or SCHEMA_PATH.read_text() != text:
            print("channels.schema.json is stale: run  python -m pai.channels.schema_gen --write", file=sys.stderr)
            return 1
        return 0
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
