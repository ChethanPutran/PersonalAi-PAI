"""The Android Camera plugin (``camera_android``, Kotlin): ``camera.capture`` and ``camera.record``.

The camera needs the Android runtime, so each capability is held to its manifest and Kotlin sources (``kotlin_kit``) and
the limits the manifest offers are compared with ``CaptureRules.kt``. Behaviour: the JVM tests in ``src/test/kotlin``.
The legacy camelCase parameter names (``outputPath``, ``maxDimension``, ``durationMs``, ``saveToGallery``) are what the
shipped ``plugin.dex`` reads; renaming them needs a rebuilt dex (see ``test_manifest_naming.py``).
"""

from __future__ import annotations

import re

import pytest
from kotlin_kit import KotlinPlugin

PLUGIN = KotlinPlugin("camera", "camera_android")
CAPABILITIES = ["camera.capture", "camera.record"]


def _const(name: str) -> int:
    return int(re.search(rf"{name} = ([\d_]+)", PLUGIN.source).group(1).replace("_", ""))


def test_the_plugin_as_a_whole_matches_its_manifest() -> None:
    assert PLUGIN.manifest["permissions"] == ["camera", "microphone", "filesystem"]
    PLUGIN.check_whole_plugin()
    android = (PLUGIN.directory / "src" / "main" / "AndroidManifest.xml").read_text()
    assert "android.permission.CAMERA" in android and "android.permission.RECORD_AUDIO" in android


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_the_capability_is_declared_dispatched_and_its_result_is_promised_honestly(cap: str) -> None:
    PLUGIN.check_capability(cap)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_using_the_camera_asks_first_and_says_why(cap: str) -> None:
    spec = PLUGIN.capability(cap)
    assert spec["requireConfirmation"] is True and spec["confirmationReason"].strip()


def test_recording_is_riskier_than_a_photo() -> None:
    assert PLUGIN.capability("camera.record")["risk"] == "high"
    assert PLUGIN.capability("camera.capture")["risk"] in {"medium", "high"}


def test_camera_capture_limits_match_the_rules_in_the_code() -> None:
    dim = PLUGIN.capability("camera.capture")["parameters"]["properties"]["maxDimension"]
    assert dim["default"] == _const("DEFAULT_MAX_DIMENSION")
    assert (dim["minimum"], dim["maximum"]) == (320, 4096) and "coerceIn(320, 4096)" in PLUGIN.source
    assert PLUGIN.capability("camera.capture")["parameters"]["properties"]["format"]["enum"] == ["jpeg"]
    assert "Only jpeg photos are supported" in PLUGIN.source


def test_camera_record_duration_limits_match_the_rules_in_the_code() -> None:
    duration = PLUGIN.capability("camera.record")["parameters"]["properties"]["durationMs"]
    assert (duration["minimum"], duration["maximum"], duration["default"]) == (
        _const("MIN_RECORD_MS"),
        _const("MAX_RECORD_MS"),
        _const("DEFAULT_RECORD_MS"),
    )


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_the_lens_choices_match_the_code(cap: str) -> None:
    lens = PLUGIN.capability(cap)["parameters"]["properties"]["lens"]
    assert lens["enum"] == ["front", "back"] and lens["default"] == "back"
    assert 'lens must be \\"front\\" or \\"back\\"' in PLUGIN.source


def test_a_result_is_only_ever_written_inside_the_plugins_own_folder() -> None:
    assert "path_not_allowed" in PLUGIN.failure_codes and "startsWith(root.path + File.separator)" in PLUGIN.source
    allowed = PLUGIN.manifest["metadata"]["allowedRoots"]
    assert allowed and all(root.endswith("/captures") for root in allowed)
    assert "filesystem" in PLUGIN.manifest["permissions"]


def test_a_busy_camera_is_reported_and_never_used_twice_at_once() -> None:
    assert (
        "camera_busy" in PLUGIN.failure_codes and "busy.tryLock()" in PLUGIN.source and "busy.unlock()" in PLUGIN.source
    )


def test_camera_stream_is_not_offered_because_a_call_returns_one_result() -> None:
    assert "camera.stream" not in PLUGIN.declared_capabilities
