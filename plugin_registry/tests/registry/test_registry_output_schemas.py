"""Every capability of the NEWEST version of every plugin declares a valid ``outputSchema``.

The planner shows the schema as the ``result:`` line and checks a ``$ref`` path against it while planning, so a
capability without one is not checked at all. Older (released, immutable) versions are not held to this: only the
newest manifest of each plugin id is.
"""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator
from registry_kit import ENTRIES, version_key


def _newest() -> list:
    best: dict[str, object] = {}
    for e in ENTRIES:
        if e.plugin_id not in best or version_key(e.version) > version_key(best[e.plugin_id].version):
            best[e.plugin_id] = e
    return sorted(best.values(), key=lambda e: e.test_id)


NEWEST = _newest()


def _problems(schema: dict) -> list[str]:
    out: list[str] = []
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return ["the result must be a JSON object: type 'object'"]
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as err:  # jsonschema.SchemaError and friends: report, do not hide
        out.append(f"not valid JSON Schema: {err}")
    props = schema.get("properties", {})
    if not isinstance(props, dict) or (not props and schema.get("additionalProperties") is not True):
        out.append("declare at least one property, or say that other fields may exist (additionalProperties: true)")
    missing = sorted(set(schema.get("required", [])) - set(props))
    if missing:
        out.append(f"required names fields that are not properties: {missing}")
    return out


@pytest.mark.parametrize("e", NEWEST, ids=lambda e: e.test_id)
def test_every_capability_of_the_newest_version_declares_a_valid_output_schema(e) -> None:
    undeclared = [c["id"] for c in e.raw["capabilities"] if not c.get("outputSchema")]
    assert not undeclared, f"{e.test_id}: no outputSchema for {undeclared}"
    bad = {c["id"]: _problems(c["outputSchema"]) for c in e.raw["capabilities"] if _problems(c["outputSchema"])}
    assert not bad, f"{e.test_id}: {bad}"
