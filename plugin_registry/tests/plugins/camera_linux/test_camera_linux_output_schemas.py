"""The Linux camera plugin (``camera_linux``, native C++): ``camera.stream`` really runs; ``camera.capture`` and
``camera.record`` need a webcam, so on a machine without one they are called for their failure (no device), and their
success shape is checked against the C++ source that builds it. A machine that HAS a camera skips the calls: a test
must never take a photo or record a video of whoever is at the keyboard."""

from __future__ import annotations

import glob
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import coerce_to_schema, conforms, host_view, invoke, library
from registry_kit import REGISTRY, latest_manifest, latest_version

CAPABILITIES = ["camera.capture", "camera.record", "camera.stream"]
SRC = REGISTRY / "camera" / latest_version("camera", "linux") / "linux" / "src"
SCHEMAS = {c["id"]: c["outputSchema"] for c in latest_manifest("camera")["capabilities"]}


@pytest.fixture(scope="module")
def so() -> Path:
    return library("camera", "libpai_camera.so", "PAI_CAMERA_SO")


def test_the_manifest_declares_the_capabilities_the_library_offers() -> None:
    assert sorted(SCHEMAS) == sorted(CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object" and set(schema.get("required", [])) <= set(schema["properties"])


def test_camera_stream_is_declared_but_always_fails_and_says_so(so) -> None:
    out = invoke(so, "camera.stream", {})
    result = host_view(out["result"])
    assert result["ok"] is False and result["error"] == out["error"] == "stream_not_implemented" and result["message"]
    assert not conforms(SCHEMAS["camera.stream"], result)


@pytest.mark.skipif(bool(glob.glob("/dev/video*")), reason="this machine has a camera: never record or photograph")
@pytest.mark.parametrize(
    "cap,params",
    [
        ("camera.capture", {}),
        ("camera.capture", {"lens": "side"}),
        ("camera.capture", {"outputPath": "/etc/pai_must_not_exist.jpg"}),
        ("camera.record", {"durationMs": 100}),
        ("camera.record", {"durationMs": 99999999, "outputPath": "../../etc/x.mp4"}),
    ],
)
def test_capture_and_record_without_a_camera_fail_cleanly(so, cap, params) -> None:
    out = invoke(so, cap, {k: str(v) for k, v in params.items()})
    result = host_view(out["result"])
    assert result["ok"] is False and out["error"] and result["message"], out
    assert out["error"] == out["error"].lower() and " " not in out["error"]
    assert not conforms(SCHEMAS[cap], result)
    assert not Path("/etc/pai_must_not_exist.jpg").exists()


@pytest.mark.parametrize(
    "cap,source,tail",
    [("camera.capture", "camera_capture.cpp", "pixelFormat"), ("camera.record", "camera_record.cpp", "has_audio")],
)
def test_the_success_result_the_source_builds_is_what_the_schema_declares(cap, source, tail) -> None:
    code = (SRC / source).read_text()
    block = code[code.index('{"ok", "true"}') :]
    block = block[: block.index("};")]
    keys = set(re.findall(r'\{"(\w+)",', block)) | set(re.findall(r'result\["(\w+)"\]', code))
    assert keys == set(SCHEMAS[cap]["properties"]), (cap, keys ^ set(SCHEMAS[cap]["properties"]))
    sample = {k: "1" for k in keys} | {"ok": "true", "has_audio": "false"}
    sample.update(
        {
            "path": "/tmp/x",
            "device": "/dev/video0",
            "pixelFormat": "MJPG",
            "resolution": "640x480",
            "framerate": "30",
            "warning": "w",
        }
    )
    assert not conforms(SCHEMAS[cap], coerce_to_schema(SCHEMAS[cap], host_view(sample))), cap


def test_record_duration_is_bounded_and_stream_asks_first_in_the_manifest():
    """The plugin does not bound `durationMs` itself, so the manifest does (the backend validates parameters against it)."""
    from registry_kit import latest_manifest

    caps = {c["id"]: c for c in latest_manifest("camera")["capabilities"]}
    duration = caps["camera.record"]["parameters"]["properties"]["durationMs"]
    assert duration["minimum"] == 1000 and duration["maximum"] == 60000
    assert caps["camera.stream"]["requireConfirmation"] is True
