"""Every built-in family has one layout (PAI-BIP-009 section 4.2), and the old import paths still work for one release."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from pai.orchestration.builtin_plugin_list import ALL_BUILTIN_PLUGINS

SRC = Path(__file__).resolve().parents[2] / "src"
CORE_PACKAGE = "pai.orchestration.builtins"
#: Core families: part of the orchestrator, always on (section 4.1 group 1).
CORE_FAMILIES = {"schedule", "task", "device", "assist"}
#: The admin test capabilities stay in `pai/api/admin/test_capabilities.py`: there is no `pai/admin` package to move
#: them to (section 4.1 and the section 7 note of the design).
ADMIN_TEST_MODULE = "pai.api.admin.test_capabilities"
SERVICE_PACKAGES = (
    "agent",
    "dataops",
    "documents",
    "maps",
    "notes",
    "text",
    "todo",
    "transfer",
    "vision",
    "watch",
    "websearch",
)


@pytest.mark.parametrize("plugin", ALL_BUILTIN_PLUGINS, ids=lambda p: p.id)
def test_a_family_is_declared_in_its_package_plugin_module_or_with_the_core(plugin) -> None:
    module = plugin.build.__module__
    if plugin.id in CORE_FAMILIES:
        assert module.startswith(CORE_PACKAGE + "."), module
    elif plugin.id == "admin_test":
        assert module == ADMIN_TEST_MODULE
    else:
        assert module.startswith("pai.") and module.endswith(".plugin"), f"{plugin.id} is declared in {module}"


def test_no_builtins_module_of_a_service_family_declares_a_plugin_any_more() -> None:
    declaring = [p.relative_to(SRC) for p in SRC.glob("pai/*/builtins.py") if "BuiltinPlugin(" in p.read_text()]
    assert not declaring, f"declare the family in plugin.py: {declaring}"


@pytest.mark.parametrize("package", SERVICE_PACKAGES)
def test_every_service_family_has_plugin_handlers_and_a_readme(package: str) -> None:
    root = SRC / "pai" / package
    assert (root / "plugin.py").is_file() and (root / "handlers.py").is_file()
    assert (root / "README.md").is_file(), f"pai/{package} needs a README (what it does, safety rules, tests)"


@pytest.mark.parametrize(
    ("old", "new", "names"),
    [
        ("pai.text.builtins", "pai.text.plugin", ("PLUGIN",)),
        ("pai.vision.builtins", "pai.vision.plugin", ("PLUGIN",)),
        ("pai.watch.builtins", "pai.watch.plugin", ("PLUGIN",)),
        ("pai.agent.builtins", "pai.agent.plugin", ("PLUGIN", "agent_plugin_info")),
        ("pai.transfer.builtins", "pai.transfer.plugin", ("TRANSFER_PLUGIN", "ARTIFACT_PLUGIN")),
        ("pai.documents.builtins", "pai.documents.plugin", ("PLUGIN", "documents_plugin_info")),
        ("pai.dataops.builtins", "pai.dataops.plugin", ("PLUGIN",)),
        ("pai.text.builtins", "pai.text.handlers", ("summarize_text", "build_text_capabilities")),
        ("pai.watch.builtins", "pai.watch.handlers", ("build_watch_capabilities", "_resolve_device")),
        ("pai.documents.builtins", "pai.documents.handlers", ("OUTPUTS", "build_document_capabilities")),
        ("pai.textlist.render", "pai.dataops.render", ("render_list", "HARD_MAX_ITEMS", "RenderResult")),
        ("pai.maps.plugin", "pai.maps.handlers", ("build_maps_capabilities",)),
        ("pai.notes.plugin", "pai.notes.handlers", ("build_notes_capabilities",)),
        ("pai.websearch.plugin", "pai.websearch.handlers", ("build_web_search_capabilities",)),
    ],
)
def test_an_old_import_path_still_gives_the_same_object(old: str, new: str, names: tuple[str, ...]) -> None:
    old_module, new_module = importlib.import_module(old), importlib.import_module(new)
    for name in names:
        assert getattr(old_module, name) is getattr(new_module, name), f"{old}.{name}"


def test_the_old_text_render_list_path_gives_the_moved_family() -> None:
    from pai.dataops import handlers
    from pai.dataops.plugin import RENDER_PLUGIN
    from pai.textlist import builtins

    assert builtins.PLUGIN is RENDER_PLUGIN and RENDER_PLUGIN.id == "text_render"
    assert builtins.OUTPUT is handlers.RENDER_OUTPUT and builtins.PARAMETERS is handlers.RENDER_PARAMETERS
    assert builtins.build_render_capabilities is handlers.build_render_capabilities
