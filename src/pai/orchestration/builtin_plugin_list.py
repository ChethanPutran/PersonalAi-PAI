"""Every family of backend capabilities, in one list (imported by app_context). Add a new family here."""

from __future__ import annotations

from pai.agent.builtins import PLUGIN as AGENT
from pai.api.admin.test_capabilities import PLUGIN as ADMIN_TEST
from pai.dataops.builtins import PLUGIN as DATA_OPS
from pai.documents.builtins import PLUGIN as DOCUMENT
from pai.maps.plugin import PLUGIN as MAPS
from pai.notes.plugin import PLUGIN as NOTES
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.orchestration.builtins.assist import PLUGIN as ASSIST
from pai.orchestration.builtins.devices import PLUGIN as DEVICE
from pai.orchestration.builtins.schedule import PLUGIN as SCHEDULE
from pai.orchestration.builtins.tasks import PLUGIN as TASK
from pai.text.builtins import PLUGIN as TEXT
from pai.textlist.builtins import PLUGIN as TEXT_RENDER
from pai.transfer.builtins import ARTIFACT_PLUGIN, TRANSFER_PLUGIN
from pai.vision.builtins import PLUGIN as VISION
from pai.watch.builtins import PLUGIN as WATCH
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
    ADMIN_TEST,
]
