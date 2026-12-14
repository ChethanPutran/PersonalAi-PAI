"""The Linux camera plugin (``camera_linux``, native C++): ``camera.capture``, ``camera.record`` and ``camera.stream``.

A test must never photograph or record whoever is at the keyboard. So every call here either is refused BEFORE the camera
opens (bad parameters: also run on a machine that has a camera) or, on a machine WITHOUT a camera, fails for want of one.
A machine that has a camera skips the calls that would open it. The success shapes (which need a camera) are checked
against the C++ that builds them and a sample with real types is validated against the declared schema.
"""

from __future__ import annotations

import glob
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, invoke, library
from registry_kit import REGISTRY, latest_manifest, latest_version

CAPABILITIES = ["camera.capture", "camera.record", "camera.stream"]
SRC = REGISTRY / "camera" / latest_version("camera", "linux") / "linux" / "src"
CAPS = {c["id"]: c for c in latest_manifest("camera", "linux")["capabilities"]}
SCHEMAS = {cid: c["outputSchema"] for cid, c in CAPS.items()}
HAS_CAMERA = bool(glob.glob("/dev/video*"))
ENVELOPE = {"ok", "error", "message", "hint"}


@pytest.fixture(scope="module")
def so() -> Path:
    return library("camera", "libpai_camera.so", "PAI_CAMERA_SO")


def test_the_manifest_declares_the_capabilities_the_library_offers(so) -> None:
    assert sorted(SCHEMAS) == sorted(CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object" and set(schema.get("required", [])) <= set(schema["properties"])
    # the library really offers all three: an unknown capability is the only thing that answers unknown_capability
    for cap in CAPABILITIES:
        assert invoke(so, cap, {"frames": 99, "durationMs": 1, "outputPath": ""})["error"] != "unknown_capability", cap
    assert invoke(so, "camera.nope", {})["error"] == "unknown_capability"


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_every_capability_that_can_see_or_hear_asks_first(cap) -> None:
    assert CAPS[cap]["requireConfirmation"] is True and CAPS[cap]["confirmationReason"].strip()
    assert "camera" in CAPS[cap]["permissions"]


@pytest.mark.parametrize(
    "cap,params",
    [
        ("camera.record", {"durationMs": 100}),  # shorter than 1 s
        ("camera.record", {"durationMs": 999}),
        ("camera.record", {"durationMs": 60001}),
        ("camera.record", {"durationMs": 99999999, "outputPath": "../../etc/x.mp4"}),
        ("camera.record", {"durationMs": "5000"}),  # typed: a number, not text
        ("camera.record", {"outputPath": ""}),
        ("camera.record", {"outputPath": "/tmp/pai/"}),
        ("camera.record", {"device": "/etc/passwd"}),
        ("camera.capture", {"outputPath": ""}),
        ("camera.capture", {"outputPath": "/tmp/pai/.."}),
        ("camera.capture", {"outputPath": 5}),
        ("camera.capture", {"device": "/dev/null"}),
        ("camera.capture", {"device": "/dev/video0; rm -rf /"}),
        ("camera.stream", {"frames": 0}),
        ("camera.stream", {"frames": 5}),
        ("camera.stream", {"frames": 2.5}),
        ("camera.stream", {"interval_ms": 99}),
        ("camera.stream", {"interval_ms": 2001}),
        ("camera.stream", {"device": "../../dev/video0"}),
    ],
)
def test_a_bad_parameter_is_refused_before_the_camera_opens(so, cap, params) -> None:
    out = invoke(so, cap, params)
    result = host_result(out)
    assert out["error"] == "bad_parameter" and result["ok"] is False and result["message"], out
    assert not conforms(SCHEMAS[cap], result)


@pytest.mark.skipif(HAS_CAMERA, reason="this machine has a camera: never record or photograph")
@pytest.mark.parametrize(
    "cap,params",
    [
        ("camera.capture", {}),
        ("camera.capture", {"lens": "side"}),
        ("camera.capture", {"outputPath": "/etc/pai_must_not_exist.jpg"}),
        ("camera.record", {"durationMs": 1000}),
        ("camera.record", {"durationMs": 60000, "outputPath": "/etc/pai_must_not_exist.mp4"}),
        ("camera.stream", {}),
        ("camera.stream", {"frames": 4, "interval_ms": 100}),
    ],
)
def test_without_a_camera_every_capability_fails_cleanly(so, cap, params) -> None:
    out = invoke(so, cap, params)
    result = host_result(out)
    assert result["ok"] is False and out["error"] and result["message"], out
    assert out["error"] == out["error"].lower() and " " not in out["error"]
    assert out["blobs"] == []
    assert not conforms(SCHEMAS[cap], result)
    assert not Path("/etc/pai_must_not_exist.jpg").exists() and not Path("/etc/pai_must_not_exist.mp4").exists()


def _keys_built_by(source: str, opener: str) -> set[str]:
    """The names the C++ puts in the success result that starts at ``opener`` (plus later ``result["x"] =`` additions)."""
    code = (SRC / source).read_text()
    start = code.index(opener)
    block = code[start : code.index("};", start)]
    function_rest = code[start : code.index("\n}\n", start)]  # additions made later in the same function
    return set(re.findall(r'\{"(\w+)",', block)) | set(re.findall(r'result\["(\w+)"\]', function_rest))


@pytest.mark.parametrize(
    "cap,source,opener,element",
    [
        ("camera.capture", "camera_capture.cpp", 'return pai::plugin::Json{\n        {"ok", true}', None),
        ("camera.record", "camera_record.cpp", 'pai::plugin::Json result = {\n                    {"ok", true}', None),
        ("camera.stream", "camera_capture.cpp", 'pai::plugin::Json result = {\n        {"ok", true}', "frames"),
    ],
)
def test_the_success_result_the_source_builds_is_what_the_schema_declares(cap, source, opener, element) -> None:
    keys = _keys_built_by(source, opener)
    if cap == "camera.stream":
        keys -= {"index", "size_bytes", "image"}  # the frames' own fields, checked below
    declared = set(SCHEMAS[cap]["properties"]) - (ENVELOPE - {"ok"})
    assert keys == declared, (cap, keys ^ declared)


def test_a_sample_of_every_success_with_real_types_fits_the_schema() -> None:
    blob = {"blob": "frame_1", "mime_type": "image/jpeg", "size": 3, "sha256": "0" * 64, "path": "/data/blobs/blob_1.jpg"}
    samples = {
        "camera.capture": {"ok": True, "path": "/tmp/p.jpg", "device": "/dev/video0", "size_bytes": 10, "width": 640,
                           "height": 480, "pixelFormat": "MJPG"},
        "camera.record": {"ok": True, "path": "/tmp/p.mp4", "device": "/dev/video0", "duration_ms": 5000, "size_bytes": 9,
                          "resolution": "640x480", "framerate": 30, "has_audio": False},
        "camera.stream": {"ok": True, "device": "/dev/video0", "width": 640, "height": 480, "pixelFormat": "MJPG",
                          "interval_ms": 500, "frame_count": 1, "frames": [{"index": 1, "size_bytes": 3, "image": blob}]},
    }
    for cap, sample in samples.items():
        assert not conforms(SCHEMAS[cap], sample), cap
    # text where a number belongs is a defect the schema must catch
    assert conforms(SCHEMAS["camera.record"], {**samples["camera.record"], "framerate": "30"})
    assert conforms(SCHEMAS["camera.stream"], {**samples["camera.stream"], "frame_count": "1"})


def test_the_manifest_bounds_what_the_library_enforces() -> None:
    duration = CAPS["camera.record"]["parameters"]["properties"]["durationMs"]
    assert duration["minimum"] == 1000 and duration["maximum"] == 60000
    stream = CAPS["camera.stream"]["parameters"]["properties"]
    assert (stream["frames"]["minimum"], stream["frames"]["maximum"]) == (1, 4)
    assert (stream["interval_ms"]["minimum"], stream["interval_ms"]["maximum"]) == (100, 2000)
