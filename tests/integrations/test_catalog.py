"""The connector files: the shipped ones follow the rules, and a broken one is refused with its name."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pai.common.enums.integrations import AuthKind, ToolEffect
from pai.integrations.capabilities import service_manifest
from pai.integrations.catalog import ConnectorFileError, load_connectors
from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS
from pai.plugins.manifest_install import load_manifest_file

SHIPPED = Path(__file__).parents[2] / "connectors"
GOOD = {
    "id": "demo",
    "name": "Demo",
    "description": "A service that exists only in this test.",
    "auth": "none",
    "url": "https://demo.example/mcp",
    "tools": {
        "send": {
            "effect": "outward",
            "description": "Send a message to one person, who sees it at once and can answer it.",
            "parameters": {"to": "Address of the person."},
            "literal": ["to"],
        }
    },
}


def write(folder: Path, name: str = "demo.yaml", **change: object) -> Path:
    (folder / name).write_text(yaml.safe_dump({**GOOD, **change}), encoding="utf-8")
    return folder


def test_the_shipped_connectors_load_and_phase_one_only_reads() -> None:
    connectors = load_connectors(SHIPPED)
    assert set(connectors) == {"github", "huggingface", "mslearn"}
    assert connectors["github"].auth is AuthKind.TOKEN and connectors["github"].url.endswith("/readonly")
    assert connectors["github"].capability_id("list_issues") == "github.list_issues"
    effects = {rule.effect for spec in connectors.values() for rule in spec.tools.values()}
    assert effects == {ToolEffect.READ}


def test_a_file_that_follows_the_rules_is_read(tmp_path: Path) -> None:
    rule = load_connectors(write(tmp_path))["demo"].tools["send"]
    assert rule.effect is ToolEffect.OUTWARD and rule.literal == ("to",) and rule.timeout_seconds == 30


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"url": "http://demo.example/mcp"}, "https"),
        ({"url": "https://user:pw@demo.example/mcp"}, "https"),
        ({"id": "x_demo"}, "reserved"),
        ({"auth": "token"}, "token_help"),
        ({"account": {"tool": "whoami", "field": "login"}}, "whoami"),
        ({"surprise": 1}, "surprise"),
        ({"tools": {}}, "tools"),
        ({"tools": {"send": {"effect": "read", "description": "Too short."}}}, "description"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "effect": "harmless"}}}, "effect"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "literal": ["cc"]}}}, "cc"),
        ({"tools": {"send": {**GOOD["tools"]["send"], "parameters": {"to": " "}}}}, "without a description"),
    ],
)
def test_a_file_that_breaks_a_rule_is_refused_by_name(tmp_path: Path, change: dict[str, object], said: str) -> None:
    with pytest.raises(ConnectorFileError, match=r"demo\.yaml") as refused:
        load_connectors(write(tmp_path, **change))
    assert said in str(refused.value)


def test_a_file_must_carry_its_own_id_and_the_folder_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConnectorFileError, match=r"must be called demo\.yaml"):
        load_connectors(write(tmp_path, name="other.yaml"))
    with pytest.raises(ConnectorFileError, match="not a folder"):
        load_connectors(tmp_path / "missing")


def test_a_shipped_connector_never_shares_its_name_with_a_plugin_or_a_built_in() -> None:
    """Its id is a capability family and a plugin id at once, so a clash would mix two sets of permissions."""
    manifests = (SHIPPED.parent / "plugin_registry" / "plugins").glob("*/*/*/manifest.json")
    plugins = [load_manifest_file(path) for path in manifests]
    taken = {p.id for p in plugins} | {c.id.split(".")[0] for p in plugins for c in p.capabilities}
    for family in ALL_BUILTIN_PLUGINS:
        taken |= {family.id, *(prefix.split(".")[0] for prefix in family.prefixes)}
    assert plugins and not taken & set(load_connectors(SHIPPED))


def test_every_shipped_tool_can_be_described_to_authorization() -> None:
    for spec in load_connectors(SHIPPED).values():
        capabilities = service_manifest(spec).capabilities
        assert {c.id for c in capabilities} == {spec.capability_id(tool) for tool in spec.tools}
        assert not any(c.requireConfirmation or c.permissions for c in capabilities)
        assert all(c.sensitiveResult is (spec.auth is not AuthKind.NONE) for c in capabilities)
