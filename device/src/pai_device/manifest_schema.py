"""Which plugin-manifest formats this device agent understands.

A manifest's ``schemaVersion`` says which structure it has. The agent never installs or loads one NEWER than it can read: it
would act on fields it does not understand. The number is kept in step with the backend's ``MANIFEST_SCHEMA_MAX`` by
``pai-sync-versions`` (single source: ``[tool.pai.versions]`` in pyproject.toml); this package imports nothing from ``pai``.
"""

from __future__ import annotations

from typing import Any

#: Newest manifest ``schemaVersion`` this agent can read (written by ``pai-sync-versions --write``).
MANIFEST_SCHEMA_MAX = 2


class ManifestSchemaError(RuntimeError):
    """The manifest is newer than this agent understands."""


def check_manifest_schema(manifest: dict[str, Any], *, maximum: int = MANIFEST_SCHEMA_MAX) -> None:
    """Raise :class:`ManifestSchemaError` when ``manifest`` declares a ``schemaVersion`` above ``maximum``.

    A missing value counts as 1 (the oldest format); a non-integer is refused, never guessed.
    """
    raw = manifest.get("schemaVersion", 1)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ManifestSchemaError(f"manifest schema {raw!r} is not a whole number")
    if raw > maximum:
        raise ManifestSchemaError(
            f"manifest schema {raw} is newer than this device agent understands (supports up to {maximum}); "
            "update the PAI device agent"
        )
