"""The built-in `notes` plugin, declared: its catalog entry (off until the user enables it) and family.

Handlers: `pai.notes.handlers`.
"""

from __future__ import annotations

from pai.notes.handlers import build_notes_capabilities
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_models import PluginRuntime
from pai.version import RUNTIME_VERSION

NOTES_PLUGIN_ID = "notes"
NOTES_CAPABILITIES = (
    "notes.create",
    "notes.list",
    "notes.get",
    "notes.update",
    "notes.delete",
    "notes.search",
    "notes.tag",
    "notes.link",
    "notes.organize",
    "notes.export",
)


def notes_plugin_info() -> PluginInfo:
    return PluginInfo(
        id=NOTES_PLUGIN_ID,
        name="Notes",
        version="1.0.0",
        description="Write, find, edit and delete your own notes. Provided by the PAI backend; nothing to install.",
        type=PluginLanguage.PYTHON,
        runtimeKind=RuntimeKind.SERVER,
        runtimeSpec=PluginRuntime(kind=RuntimeKind.SERVER, nativeModule="pai.notes", minPaiVersion=RUNTIME_VERSION),
        capabilities=list(NOTES_CAPABILITIES),
        requiresConfirmation=False,
        builtin=True,
    )


PLUGIN = BuiltinPlugin(
    id="notes",
    title="Notes",
    summaries={"notes": "Create, find, read, change or delete the user's notes kept in PAI"},
    requires=("note_store",),
    info=notes_plugin_info,
    keywords="note notes memo jot journal",
    build=lambda deps: build_notes_capabilities(deps["note_store"], max_chars=deps.get("notes_max_chars", 20_000)),
)
