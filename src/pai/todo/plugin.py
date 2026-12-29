"""The built-in ``todo`` plugin, declared: its catalog entry (off until the user enables it) and family.

Handlers: ``pai.todo.handlers``.
"""

from __future__ import annotations

from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_models import PluginRuntime
from pai.todo.handlers import build_todo_capabilities
from pai.version import RUNTIME_VERSION

TODO_PLUGIN_ID = "todo"
TODO_CAPABILITIES = ("todo.add", "todo.list", "todo.update", "todo.complete", "todo.reopen", "todo.delete")


def todo_plugin_info() -> PluginInfo:
    """The entry in the plugin lists, with the user's switch."""
    return PluginInfo(
        id=TODO_PLUGIN_ID,
        name="To-do",
        version="1.0.0",
        description="Your to-do lists, with due dates and reminders. Provided by the PAI backend; nothing to install.",
        type=PluginLanguage.PYTHON,
        runtimeKind=RuntimeKind.SERVER,
        runtimeSpec=PluginRuntime(kind=RuntimeKind.SERVER, nativeModule="pai.todo", minPaiVersion=RUNTIME_VERSION),
        capabilities=list(TODO_CAPABILITIES),
        requiresConfirmation=False,
        builtin=True,
    )


PLUGIN = BuiltinPlugin(
    id=TODO_PLUGIN_ID,
    title="To-do",
    summaries={
        "todo": "Add, list, change, complete or delete things on the user's to-do and shopping lists, with due dates and reminders",
    },
    requires=("todo_store",),
    info=todo_plugin_info,
    keywords="todo todos to-do due overdue tick ticked shopping grocery groceries errand errands chore chores",
    build=lambda deps: build_todo_capabilities(deps["todo_store"]),
)
