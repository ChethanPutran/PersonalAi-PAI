"""Static checks for the Kotlin (Android) plugins, which cannot run in CI (they need the Android runtime and Gradle).

What IS checkable everywhere is the contract between a plugin's manifest and its Kotlin sources: the capabilities it
declares are the ones the class lists and dispatches, every declared parameter is read by the code (and the code reads no
undeclared one), every key an ``outputSchema`` promises is built somewhere in the sources, and every failure code is a
stable snake_case word. The behaviour itself is exercised by the JVM unit tests next to each plugin (``src/test/kotlin``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from registry_kit import REGISTRY, version_key

SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT = re.compile(r"^\s*//.*$", re.M)
_LIST_ITEMS = re.compile(r'"([^"]+)"')


def _strip_comments(text: str) -> str:
    return _LINE_COMMENT.sub("", _BLOCK_COMMENT.sub("", text))


@dataclass(frozen=True)
class KotlinPlugin:
    """The newest Android build of one plugin id in the registry: manifest plus Kotlin sources."""

    folder: str
    plugin_id: str
    #: Parameter names the code accepts as aliases of a declared one (kept so an older plan keeps working).
    aliases: frozenset[str] = field(default_factory=frozenset)
    #: Declared names the code reads through a helper (``point("from")``) instead of ``params["x"]``.
    helper_reads: frozenset[str] = field(default_factory=frozenset)

    @cached_property
    def directory(self) -> Path:
        found = [
            d
            for d in (REGISTRY / self.folder).iterdir()
            if (d / "android" / "manifest.json").is_file()
            and json.loads((d / "android" / "manifest.json").read_text())["id"] == self.plugin_id
        ]
        assert found, f"no Android build of {self.plugin_id} in {self.folder}"
        return max(found, key=lambda d: version_key(d.name)) / "android"

    @cached_property
    def manifest(self) -> dict[str, Any]:
        return json.loads((self.directory / "manifest.json").read_text())

    @cached_property
    def source(self) -> str:
        files = sorted((self.directory / "src" / "main" / "kotlin").rglob("*.kt"))
        assert files, f"no Kotlin sources under {self.directory}"
        return "\n".join(_strip_comments(f.read_text(encoding="utf-8")) for f in files)

    def capability(self, cap_id: str) -> dict[str, Any]:
        return next(c for c in self.manifest["capabilities"] if c["id"] == cap_id)

    def _listof(self, name: str) -> list[str]:
        match = re.search(rf"override val {name} = listOf\((.*?)\)", self.source, re.S)
        return _LIST_ITEMS.findall(match.group(1)) if match else []

    @cached_property
    def declared_capabilities(self) -> list[str]:
        return self._listof("capabilities")

    @cached_property
    def declared_permissions(self) -> list[str]:
        return self._listof("permissions")

    @cached_property
    def parameters_read(self) -> set[str]:
        """Names read as ``params["x"]`` / ``p["x"]``, plus names passed to a ``point("x")``-style helper."""
        return set(re.findall(r'\b(?:params|p)\["(\w+)"\]', self.source))

    @cached_property
    def result_keys(self) -> set[str]:
        """Every key some function builds with ``"key" to value``."""
        return set(re.findall(r'"(\w+)"\s+to\b', self.source))

    @cached_property
    def failure_codes(self) -> set[str]:
        return set(re.findall(r'(?:failure|Error)\(\s*"(\w+)"', self.source))

    def is_dispatched(self, cap_id: str) -> bool:
        return bool(re.search(rf'"{re.escape(cap_id)}"\s*->', self.source)) or bool(
            re.search(rf'capability\s*!=\s*"{re.escape(cap_id)}"', self.source)
        )

    # ── the checks every capability of every Kotlin plugin must pass ─────────────────────────────────────────────
    def check_capability(self, cap_id: str, dynamic_keys: frozenset[str] = frozenset()) -> None:
        """``dynamic_keys``: result keys the code builds from data (a section name) instead of a ``"key" to`` literal."""
        cap = self.capability(cap_id)
        assert cap_id in self.declared_capabilities, f"{cap_id}: the class does not list it in `capabilities`"
        assert self.is_dispatched(cap_id), f"{cap_id}: no branch of invoke() handles it"
        assert len(cap["description"].strip()) >= 15, f"{cap_id}: describe it for the planner"
        params = cap["parameters"]
        assert params["type"] == "object"
        props = set(params.get("properties", {}))
        assert set(params.get("required", [])) <= props, f"{cap_id}: required names that are not parameters"
        if cap.get("requireConfirmation"):
            assert cap.get("confirmationReason", "").strip(), f"{cap_id}: asks first without saying why"
        schema = cap["outputSchema"]
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object" and schema["properties"].get("ok") == {"type": "boolean"}, "`ok` is a boolean"
        promised = _property_names(schema) - dynamic_keys
        assert promised <= self.result_keys, (
            f"{cap_id}: promised but never built: {sorted(promised - self.result_keys)}"
        )

    def check_whole_plugin(self) -> None:
        manifest_ids = [c["id"] for c in self.manifest["capabilities"]]
        assert sorted(self.declared_capabilities) == sorted(manifest_ids), (
            "manifest and class list different capabilities"
        )
        assert sorted(self.declared_permissions) == sorted(self.manifest.get("permissions", [])), (
            "manifest and class declare different permissions"
        )
        declared = {n for c in self.manifest["capabilities"] for n in c["parameters"].get("properties", {})}
        unread = declared - self.parameters_read - self.helper_reads
        assert not unread, f"declared but never read by the code: {sorted(unread)}"
        undeclared = self.parameters_read - declared - self.aliases
        assert not undeclared, f"read by the code but not declared in the manifest: {sorted(undeclared)}"
        assert {"no_context_attached", "unknown_capability", "device_error"} <= self.failure_codes
        bad = {c for c in self.failure_codes if not SNAKE.match(c)}
        assert not bad, f"failure codes must be snake_case: {sorted(bad)}"
        assert self.manifest["runtime"]["kind"] == "device" and "server" not in self.manifest["deviceTypes"]
        assert (self.directory / "artifact" / "plugin.dex").is_file()


def _property_names(schema: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(schema, dict):
        for key, sub in (schema.get("properties") or {}).items():
            names.add(key)
            names |= _property_names(sub)
        items = schema.get("items")
        if items is not None:
            names |= _property_names(items)
    return names
