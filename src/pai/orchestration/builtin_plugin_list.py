"""Every family of backend capabilities, in one list (imported by app_context). Add a new family here.

Core families come from `pai.orchestration.builtins.*`; every other family is imported from `pai.<family>.plugin`
(PAI-BIP-009), the one module that declares it.
"""

from __future__ import annotations

from pai.agent.plugin import PLUGIN as AGENT
from pai.api.admin.test_capabilities import PLUGIN as ADMIN_TEST
from pai.dataops.plugin import PLUGIN as DATA_OPS
from pai.dataops.plugin import RENDER_PLUGIN as TEXT_RENDER
from pai.documents.plugin import PLUGIN as DOCUMENT
from pai.maps.plugin import PLUGIN as MAPS
from pai.notes.plugin import PLUGIN as NOTES
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.orchestration.builtins.assist import PLUGIN as ASSIST
from pai.orchestration.builtins.devices import PLUGIN as DEVICE
from pai.orchestration.builtins.schedule import PLUGIN as SCHEDULE
from pai.orchestration.builtins.tasks import PLUGIN as TASK
from pai.situation.plugin import PLUGIN as SITUATION
from pai.text.plugin import PLUGIN as TEXT
from pai.todo.plugin import PLUGIN as TODO
from pai.transfer.plugin import ARTIFACT_PLUGIN, TRANSFER_PLUGIN
from pai.vision.plugin import PLUGIN as VISION
from pai.watch.plugin import PLUGIN as WATCH
from pai.websearch.plugin import PLUGIN as WEB_SEARCH

ALL_BUILTIN_PLUGINS: list[BuiltinPlugin] = [
    SCHEDULE,
    TASK,
    DEVICE,
    TEXT,
    TEXT_RENDER,
    DATA_OPS,
    ASSIST,
    AGENT,
    WATCH,
    TRANSFER_PLUGIN,
    ARTIFACT_PLUGIN,
    VISION,
    DOCUMENT,
    WEB_SEARCH,
    MAPS,
    NOTES,
    TODO,
    SITUATION,
    ADMIN_TEST,
]
