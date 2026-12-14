"""What the plugin registry assumes about the backend, checked from the BACKEND side.

`plugin_registry/tests` stands on its own (no `pai` import: manifest rules, layout, naming, what each artifact does). Anything
that needs the backend lives here: its enums, its manifest-format range, its risk table and bound parameters.
"""

import json
import re
from pathlib import Path

from pai.common.enums.device import DevicePlatform, DeviceType
from pai.common.enums.permission import RiskLevel
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY
from pai.version import MANIFEST_SCHEMA_MAX, MANIFEST_SCHEMA_MIN

PLUGINS = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
STRUCTURE_TEST = (
    Path(__file__).resolve().parents[2] / "plugin_registry" / "tests" / "registry" / "test_registry_structure.py"
)


def _manifests() -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(PLUGINS.glob("*/*/*/manifest.json"))]


def test_every_manifest_uses_a_format_the_backend_reads():
    for m in _manifests():
        assert MANIFEST_SCHEMA_MIN <= m["schemaVersion"] <= MANIFEST_SCHEMA_MAX, (m["id"], m["version"])


def test_the_registrys_copy_of_the_platform_and_device_type_vocabulary_matches_the_backend():
    text = STRUCTURE_TEST.read_text()
    platforms = set(
        re.search(r"KNOWN_PLATFORMS = (\{.*?\})", text)
        .group(1)
        .replace('"', "")
        .strip("{}")
        .replace(" ", "")
        .split(",")
    )
    assert platforms == {p.value for p in DevicePlatform}
    device_types = set(re.findall(r'"(phone|tablet|laptop|desktop)"', text)) | {"server"}
    assert device_types <= {d.value for d in DeviceType}


def test_every_server_ops_capability_that_asks_first_has_a_risk_and_a_binding():
    latest = {}
    for m in _manifests():
        if m["id"] in ("system_server", "git_server", "docker_server"):
            latest[m["id"]] = m
    for m in latest.values():
        for c in m["capabilities"]:
            assert c["id"] in CAPABILITY_RISK_REGISTRY, c["id"]  # none falls back to the default risk
    assert BOUND_PARAMETERS["process.kill"] == ("pid",) and BOUND_PARAMETERS["docker.restart"] == ("container",)
    assert CAPABILITY_RISK_REGISTRY["process.kill"] == RiskLevel.HIGH == CAPABILITY_RISK_REGISTRY["docker.stop"]
