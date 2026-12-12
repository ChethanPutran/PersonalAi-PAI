"""Manifest `postconditions` and `sideEffects`: accepted by BOTH validation layers when right, refused when wrong."""
import copy
import json
from pathlib import Path

import pytest

from pai.plugins import manifest_install as MI

REPO = Path(__file__).resolve().parents[2]
BASE = json.loads(sorted((REPO / "plugin_registry/plugins").glob("*/*/*/manifest.json"))[0].read_text())


def with_cap(**extra):
    raw = copy.deepcopy(BASE)
    raw["capabilities"][0].update(extra)
    return raw


def accepted(raw):
    MI.validate_dict(raw)                       # layer 1: JSON schema
    return MI.validate_manifest(raw)            # layers 1 + 2


def refused(raw):
    with pytest.raises(Exception):
        accepted(raw)


def test_a_capability_can_declare_postconditions_and_side_effects():
    m = accepted(with_cap(sideEffects="irreversible", postconditions=[
        {"type": "not_empty", "path": "/entries", "message": "The listing is empty"},
        {"type": "min_items", "path": "/entries", "n": 1},
        {"type": "one_of", "path": "/status", "values": ["ok", "done"]},
        {"type": "contains", "path": "/text", "text": "Introduction"},
        {"type": "has_field", "path": "/id"},
    ]))
    cap = m.capabilities[0]
    assert cap.sideEffects == "irreversible" and [p.type for p in cap.postconditions] == [
        "not_empty", "min_items", "one_of", "contains", "has_field"]


def test_nothing_declared_is_the_default_and_changes_nothing():
    cap = accepted(with_cap()).capabilities[0]
    assert cap.postconditions == [] and cap.sideEffects is None


@pytest.mark.parametrize("bad", [
    {"type": "regex", "path": "/a"},                           # no regular expressions, on purpose
    {"type": "min_items", "path": "/a"},                       # needs n
    {"type": "one_of", "path": "/a"},                          # needs values
    {"type": "contains", "path": "/a"},                        # needs text
    {"type": "not_empty", "path": "entries"},                  # not a JSON pointer
    {"type": "not_empty", "extra": 1},                         # unknown key
    {"type": "contains", "path": "/a", "text": "x" * 201},
    {"type": "not_empty", "message": "m" * 301},
    {"path": "/a"},                                            # no type
])
def test_a_wrong_postcondition_is_refused_by_the_schema_or_the_model(bad):
    refused(with_cap(postconditions=[bad]))


def test_side_effects_must_be_one_of_the_known_words_and_there_is_a_cap_on_checks():
    refused(with_cap(sideEffects="sometimes"))
    refused(with_cap(postconditions=[{"type": "not_empty"}] * 21))


def test_a_capability_can_declare_that_it_needs_a_gpu_and_the_default_is_no():
    assert accepted(with_cap(needsGpu=True)).capabilities[0].needsGpu is True
    assert accepted(with_cap()).capabilities[0].needsGpu is False
    refused(with_cap(needsGpu="yes"))
