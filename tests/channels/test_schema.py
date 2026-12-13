"""One JSON Schema for every frame, shared with the device and the app. These tests keep it honest."""

import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from pai.channels import schema_gen
from pai.channels.models import DeviceFrame, ServerToDeviceFrame, SubscriberFrame

FAMILIES = {"device": DeviceFrame, "server_to_device": ServerToDeviceFrame, "subscriber": SubscriberFrame}
FIXTURES = sorted(schema_gen.FIXTURES_DIR.glob("*.json"))


def _schema():
    return json.loads(schema_gen.SCHEMA_PATH.read_text())


def _validator(family: str) -> Draft202012Validator:
    s = _schema()
    return Draft202012Validator({"$schema": s["$schema"], "$defs": s["$defs"], **s["families"][family]})


def test_the_committed_schema_is_up_to_date():
    assert schema_gen.SCHEMA_PATH.read_text() == schema_gen.render(), (
        "run: .venv/bin/python -m pai.channels.schema_gen --write"
    )
    assert schema_gen.main(["--check"]) == 0


def test_the_schema_is_itself_valid_json_schema_and_names_the_protocol_version():
    s = _schema()
    Draft202012Validator.check_schema({"$schema": s["$schema"], "$defs": s["$defs"], **s["families"]["device"]})
    assert s["x-protocol-version"] == 1 and set(s["families"]) == set(FAMILIES)


def test_there_are_fixtures_for_every_frame_type_valid_and_invalid():
    valid_types, invalid = set(), 0
    for f in FIXTURES:
        data = json.loads(f.read_text())
        if data["valid"]:
            valid_types.add(data["frame"]["type"])
        else:
            invalid += 1
    assert {
        "channel.data",
        "channel.event",
        "channel.open",
        "channel.close",
        "channel.update",
        "channel.keepalive",
        "hello",
        "data",
        "gap",
        "state",
        "closed",
    } <= valid_types
    assert invalid >= 8


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_the_json_schema_and_the_pydantic_models_agree_on_every_fixture(path):
    data = json.loads(path.read_text())
    family, frame, expect = data["family"], data["frame"], data["valid"]
    by_schema = not list(_validator(family).iter_errors(frame))
    if data.get("schema_cannot_express"):
        # A rule JSON Schema cannot state (a cross-field comparison): the schema accepts it, so each implementation
        # (server, device, app) must refuse it in code. The Python model does; the fixture documents the duty.
        assert by_schema is True
        with pytest.raises(ValidationError):
            TypeAdapter(FAMILIES[family]).validate_python(frame)
        return
    try:
        TypeAdapter(FAMILIES[family]).validate_python(frame)
        by_model = True
    except ValidationError:
        by_model = False
    assert by_schema == by_model == expect, f"{path.name}: schema={by_schema} model={by_model} expected={expect}"


def test_the_kind_descriptor_schema_is_in_the_shared_file():
    s = _schema()
    assert "KindDescriptor" in s["$defs"] and "KindRequires" in s["$defs"]
