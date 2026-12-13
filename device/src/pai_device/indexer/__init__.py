"""Document indexing on the device: extract text from the user's allowed files, chunk it, send it to the backend."""

from .extract import PDF_INSTALL_HINT, pdf_available
from .runner import DocumentIndexer, IndexStopped, Report, enabled, policy_changed

__all__ = [
    "PDF_INSTALL_HINT",
    "DocumentIndexer",
    "IndexStopped",
    "Report",
    "enabled",
    "pdf_available",
    "policy_changed",
]
