"""Every built-in family has one layout (PAI-BIP-009 section 4.2), and the re-exports under the old names are gone."""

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


def test_no_service_family_has_a_builtins_module_any_more() -> None:
    old = [str(p.relative_to(SRC)) for p in SRC.glob("pai/*/builtins.py")]
    assert not old, f"declare the family in plugin.py, its handlers in handlers.py: {old}"


@pytest.mark.parametrize("package", SERVICE_PACKAGES)
def test_every_service_family_has_plugin_handlers_and_a_readme(package: str) -> None:
    root = SRC / "pai" / package
    assert (root / "plugin.py").is_file() and (root / "handlers.py").is_file()
    assert (root / "README.md").is_file(), f"pai/{package} needs a README (what it does, safety rules, tests)"


@pytest.mark.parametrize(
    ("plugin", "handlers", "names"),
    [
        ("pai.maps.plugin", "pai.maps.handlers", ("build_maps_capabilities",)),
        ("pai.notes.plugin", "pai.notes.handlers", ("build_notes_capabilities",)),
        ("pai.websearch.plugin", "pai.websearch.handlers", ("build_web_search_capabilities",)),
    ],
)
def test_a_plugin_module_uses_the_builder_of_its_handlers(plugin: str, handlers: str, names: tuple[str, ...]) -> None:
    plugin_module, handlers_module = importlib.import_module(plugin), importlib.import_module(handlers)
    for name in names:
        assert getattr(plugin_module, name) is getattr(handlers_module, name), f"{plugin}.{name}"
