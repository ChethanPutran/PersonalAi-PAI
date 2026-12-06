import pytest
from jsonschema import Draft202012Validator

from pai.channels.descriptor import KindDescriptor, parse_ref
from pai.channels.kinds import ItemError, KindRegistry, ParamError, default_registry
from pai.channels.kinds.log_tail import DESCRIPTOR, LogTailKind

KIND = LogTailKind()


# ---------------------------------------------------------------- descriptor
def test_the_log_tail_descriptor_is_the_one_in_the_design():
    d = DESCRIPTOR
    assert d.ref == "log.tail/1" and d.content_type == "text/line"
    assert d.delivery == "live" and d.transport == "ws-relay"
    assert d.requires.source_plugin == "files" and d.requires.device_switches == ["allow_log_streaming"]
    assert d.updatable == ["backlog_lines"]                       # never path, redaction or limits
    Draft202012Validator.check_schema(d.params_schema)
    Draft202012Validator.check_schema(d.item_schema)


def test_the_schemas_are_generated_from_the_models_that_enforce_them():
    assert "path" in DESCRIPTOR.params_schema["required"]
    assert set(DESCRIPTOR.item_schema["properties"]) == {"text", "ts"}
    assert DESCRIPTOR.params_schema["additionalProperties"] is False


def test_the_wire_form_round_trips():
    assert KindDescriptor.model_validate(DESCRIPTOR.wire()) == DESCRIPTOR


@pytest.mark.parametrize("name", ["Log.tail", "log..tail", "log tail", "", ".log", "log.", "1log"])
def test_a_bad_kind_name_is_refused(name):
    with pytest.raises(ValueError):
        KindDescriptor(name=name, version=1, content_type="text/line", params_schema={}, item_schema={})


def test_a_descriptor_with_an_invalid_json_schema_is_refused():
    with pytest.raises(ValueError):
        KindDescriptor(name="x.y", version=1, content_type="t/x", params_schema={"type": "not-a-type"}, item_schema={})


@pytest.mark.parametrize("ref,want", [("log.tail/1", ("log.tail", 1)), ("a/12", ("a", 12))])
def test_parse_ref(ref, want):
    assert parse_ref(ref) == want


@pytest.mark.parametrize("bad", ["log.tail", "log.tail/0", "log.tail/-1", "log.tail/x", "/1", "", "Log/1", "log.tail/1/2"])
def test_parse_ref_refuses_anything_else(bad):
    with pytest.raises(ValueError):
        parse_ref(bad)


# ---------------------------------------------------------------- registry
def test_the_default_registry_has_log_tail_and_matches_a_device_list():
    r = default_registry()
    assert r.refs() == ["log.tail/1"]
    assert r.get("log.tail", 1) is not None and r.get("log.tail", 2) is None and r.get("nope", 1) is None
    assert r.get_ref("log.tail/1").descriptor.ref == "log.tail/1"
    assert r.supported_by(["log.tail/1", "log.tail/2", "screen.share/1"]) == ["log.tail/1"]
    assert [d.ref for d in r.descriptors()] == ["log.tail/1"]


def test_a_kind_cannot_be_registered_twice():
    r = KindRegistry()
    r.register(LogTailKind())
    with pytest.raises(ValueError):
        r.register(LogTailKind())


def test_log_tail_implements_the_kind_protocol():
    from pai.channels.kinds import ChannelKind
    assert isinstance(KIND, ChannelKind)


# ---------------------------------------------------------------- params
def test_defaults_are_filled_in():
    p = KIND.validate_params({"path": "/home/me/train.log"})
    assert p == {"path": "/home/me/train.log", "backlog_lines": 200, "follow": True, "strip_ansi": True, "redact_extra": []}


def test_a_snapshot_and_extra_redaction_are_accepted():
    p = KIND.validate_params({"path": "~/runs/a.log", "follow": False, "backlog_lines": 0, "redact_extra": [r"token=\w+"]})
    assert p["follow"] is False and p["backlog_lines"] == 0 and p["redact_extra"] == [r"token=\w+"]


@pytest.mark.parametrize("params", [
    {},                                                           # no path
    {"path": ""},
    {"path": "relative/train.log"},
    {"path": "/home/me/../../etc/passwd"},
    {"path": "/home/me/a\x00.log"},
    {"path": "/" + "a" * 1100},
    {"path": "/a.log", "backlog_lines": 1001},
    {"path": "/a.log", "backlog_lines": -1},
    {"path": "/a.log", "follow": "maybe"},
    {"path": "/a.log", "redact_extra": ["(a+)+$"]},               # exponential time
    {"path": "/a.log", "redact_extra": ["("]},                    # not a regex
    {"path": "/a.log", "redact_extra": ["x" * 201]},
    {"path": "/a.log", "redact_extra": ["a"] * 11},
    {"path": "/a.log", "color": "red"},                           # unknown field
    {"path": "/a.log", "redact": ["x"]},                          # the old name must not be accepted
])
def test_bad_params_are_refused_with_a_plain_message(params):
    with pytest.raises(ParamError) as e:
        KIND.validate_params(params)
    assert str(e.value)


def test_validate_params_does_not_mutate_its_input():
    src = {"path": "/a.log"}
    KIND.validate_params(src)
    assert src == {"path": "/a.log"}


def test_path_of():
    assert KIND.path_of({"path": "/a.log"}) == "/a.log"
    assert KIND.path_of({}) is None and KIND.path_of({"path": 3}) is None


# ---------------------------------------------------------------- items
def test_a_good_item_passes():
    assert KIND.validate_item({"text": "step 1 loss 2.0", "ts": 1765012345.1}) == {"text": "step 1 loss 2.0", "ts": 1765012345.1}


@pytest.mark.parametrize("item", [{}, {"text": "x"}, {"ts": 1}, {"text": 5, "ts": 1}, {"text": "x", "ts": -1},
                                  {"text": "x", "ts": 1, "extra": 1}, {"text": "x" * 4097, "ts": 1}])
def test_a_bad_item_is_refused(item):
    with pytest.raises(ItemError):
        KIND.validate_item(item)


def test_the_line_limit_is_in_bytes_not_characters():
    ok = "é" * 2048                                                # 4096 bytes
    assert KIND.validate_item({"text": ok, "ts": 1})
    with pytest.raises(ItemError):
        KIND.validate_item({"text": "é" * 2049, "ts": 1})          # 4098 bytes, only 2049 characters


def test_an_item_error_never_echoes_the_content():
    secret = "sk-SUPERSECRET-" + "x" * 5000
    with pytest.raises(ItemError) as e:
        KIND.validate_item({"text": secret, "ts": 1})
    assert "SUPERSECRET" not in str(e.value) and "SUPERSECRET" not in repr(e.value)
    with pytest.raises(ItemError) as e2:
        KIND.validate_item({"text": "sk-SUPERSECRET", "ts": "not a number"})
    assert "SUPERSECRET" not in str(e2.value)
