"""Deprecated import path (PAI-BIP-009): the family is declared in `pai.documents.plugin` and its handlers are in
`pai.documents.handlers`. Kept for one release for outside callers; removed in the next cleanup."""

from pai.documents.handlers import OUTPUTS, build_document_capabilities
from pai.documents.plugin import DOCUMENTS_CAPABILITIES, DOCUMENTS_PLUGIN_ID, PLUGIN, documents_plugin_info

__all__ = [
    "DOCUMENTS_CAPABILITIES",
    "DOCUMENTS_PLUGIN_ID",
    "OUTPUTS",
    "PLUGIN",
    "build_document_capabilities",
    "documents_plugin_info",
]
