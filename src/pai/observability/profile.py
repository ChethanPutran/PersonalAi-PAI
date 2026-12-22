"""PAI's settings for the standalone ``pai-trace`` package.

``pai_trace`` knows nothing about PAI. This module gives it what is PAI-specific, in one call made before anything is
traced (``pai.observability`` runs it on import, the server lifespan and ``tests/conftest.py`` call it explicitly):

- the per-capability rules for plugins released before manifests could declare ``sensitive`` / ``sensitiveResult``
  (released plugin versions are immutable, so the rules stay here);
- the device enrollment secret shape (``pai_enr_...``) for text redaction;
- ``src/pai`` as the source root that failed spans point into (the admin AI's ``read_source`` takes that form).
"""

from __future__ import annotations

from pathlib import Path

from pai_trace import code_refs, redact, sensitive

# capability id -> (sensitive parameter names, output is sensitive)
SENSITIVE_DEFAULTS: dict[str, tuple[set[str], bool]] = {
    "keyboard.type": ({"text"}, False),
    "computer.type": ({"text"}, False),
    "clipboard.write": ({"text"}, False),
    "clipboard.read": (set(), True),
    "files.write": ({"content"}, False),
    "files.read": (set(), True),
    "contacts.search": (set(), True),
    "contacts.get": (set(), True),
}

ENROLLMENT_SECRET_PATTERN = r"\bpai_enr_[A-Za-z0-9_\-]+"
ENROLLMENT_SECRET_MASK = "pai_enr_***"

PAI_PACKAGE_DIR = Path(__file__).resolve().parents[1]  # .../src/pai
PAI_SOURCE_PREFIX = "src/pai"


def install_pai_tracing() -> None:
    """Apply PAI's rules to ``pai_trace`` (idempotent: safe to call any number of times)."""
    sensitive.set_defaults(SENSITIVE_DEFAULTS)
    redact.add_pattern(ENROLLMENT_SECRET_PATTERN, ENROLLMENT_SECRET_MASK)
    code_refs.configure_code_roots({PAI_PACKAGE_DIR: PAI_SOURCE_PREFIX})
