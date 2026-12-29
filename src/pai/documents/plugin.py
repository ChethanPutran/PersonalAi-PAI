"""The built-in `documents` plugin, declared: its catalog entry (the user switch) and the `document` family.

Handlers: `pai.documents.handlers`.
"""

from __future__ import annotations

from pai.documents.handlers import build_document_capabilities
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.plugins.manifest_enums import PluginLanguage, RuntimeKind
from pai.plugins.manifest_info import PluginInfo
from pai.plugins.manifest_models import PluginRuntime
from pai.version import RUNTIME_VERSION

DOCUMENTS_PLUGIN_ID = "documents"
DOCUMENTS_CAPABILITIES = (
    "document.search",
    "document.list",
    "document.create",
    "document.read",
    "document.write",
    "document.parse",
    "document.extract_tables",
    "document.query_table",
    "document.summarize",
    "document.index",
    "document.unindex",
    "document.ask",
    "document.generate_image",
    "document.generate_audio",
    "document.generate_video",
    "document.ocr",
)


def documents_plugin_info() -> PluginInfo:
    """Built-in plugin: off until the user enables it (Settings > Plugins), then on for all their devices."""
    return PluginInfo(
        id=DOCUMENTS_PLUGIN_ID,
        name="Documents",
        version="1.0.0",
        description=(
            "Create, read, write and summarize your documents of any kind (Excel, Word, PDF, text), generate images, speech "
            "and video into them, read text from images and scans (OCR), index them on request and ask questions about them and about the files in the folders you allowed. Provided by the PAI backend; nothing to install."
        ),
        type=PluginLanguage.PYTHON,
        runtimeKind=RuntimeKind.SERVER,
        runtimeSpec=PluginRuntime(kind=RuntimeKind.SERVER, nativeModule="pai.documents", minPaiVersion=RUNTIME_VERSION),
        capabilities=list(DOCUMENTS_CAPABILITIES),
        requiresConfirmation=False,
        builtin=True,
    )


PLUGIN = BuiltinPlugin(
    id="document",
    title="Documents",
    summaries={
        "document": "Read, search, create, edit or summarize uploaded documents (PDF, Word, Excel, text), OCR, and generate images, audio or video",
    },
    requires=("document_service",),
    info=documents_plugin_info,
    build=lambda deps: build_document_capabilities(
        deps["document_service"],
        llm=deps.get("llm"),
        guard=deps.get("prompt_guard"),
        generation=deps.get("generation"),
        ocr=deps.get("ocr"),
        ocr_engines=deps.get("ocr_engines"),
        timezone=deps.get("timezone", "UTC"),
    ),
)
