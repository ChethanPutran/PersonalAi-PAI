"""File-based prompt template registry with versioning.

Layout: a prompt id ``planning.goal_decomposition`` lives in ``<root>/planning/goal_decomposition/`` with a ``_meta.yaml``
(``current``, ``variables``, ``versions``) and one ``<version>.j2`` file per version.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from jinja2.exceptions import UndefinedError

from pai_prompts.config import PromptRegistryConfig

logger = logging.getLogger(__name__)

# `{{ name` at the start of an output expression: the variables a template reads (a cheap, regex-level check).
_VARIABLE_USE = re.compile(r"{{\s*(\w+)")
# Names a template may use without declaring them (`loop` is Jinja's own).
JINJA_BUILTINS: frozenset[str] = frozenset({"loop"})


@dataclass(frozen=True)
class PromptTemplate:
    """One loaded version of a prompt: its source, a short content hash and its ``versions:`` entry from the meta."""

    id: str
    version: str
    source: str
    sha256: str
    meta: dict[str, Any]
    jinja_template: Any = field(repr=False)

    def render(self, **variables: Any) -> str:
        """Render with ``variables``; a variable the template needs but did not get raises ``ValueError``."""
        try:
            rendered: str = self.jinja_template.render(**variables)
            return rendered
        except UndefinedError as exc:
            raise ValueError(
                f"Prompt {self.id}@{self.version}: missing variable — {exc}. "
                f"Declared variables: {sorted(self.meta.get('variables', {}))}"
            ) from exc


class PromptRegistry:
    """Loads Jinja2 templates from `<root>/<path>/_meta.yaml` + version files.

    Version resolution:
      1. Explicit `version=` argument
      2. `current:` field in `_meta.yaml`
      3. Fail fast — never silently pick a wrong version

    In `frozen` mode (production), templates are loaded once at construction
    and edits on disk are ignored until restart. In dev mode, edits are
    picked up on the next `get()` — no restart needed.
    """

    def __init__(
        self,
        config: PromptRegistryConfig,
    ) -> None:
        self.root = Path(config.root).resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"Prompt root not found: {self.root}")

        self.frozen = config.frozen
        self.override_versions = config.override_versions or {}

        self._jinja = Environment(
            loader=FileSystemLoader(str(self.root)),
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=True,
        )
        self._cache: dict[str, PromptTemplate] = {}

        logger.info(
            "PromptRegistry initialized root=%s frozen=%s overrides=%s",
            self.root,
            self.frozen,
            self.override_versions or {},
        )

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def get(
        self,
        prompt_id: str,
        version: str | None = None,
    ) -> PromptTemplate:
        """The template of ``prompt_id`` at ``version`` (else the configured override, else ``current:``)."""
        # CLI/env override beats everything — useful for A/B testing
        effective_version = version or self.override_versions.get(prompt_id) or None
        cache_key = f"{prompt_id}@{effective_version or 'auto'}"

        if self.frozen and cache_key in self._cache:
            return self._cache[cache_key]

        meta = self.load_meta(prompt_id)
        resolved = effective_version or meta["current"]

        if resolved not in meta.get("versions", {}):
            raise KeyError(
                f"{prompt_id}: version {resolved!r} not declared in "
                f"_meta.yaml. Available: {sorted(meta.get('versions', {}))}"
            )

        template_path = self.root / prompt_id.replace(".", "/") / f"{resolved}.j2"
        if not template_path.is_file():
            raise FileNotFoundError(f"{prompt_id}: template file missing at {template_path}")

        source = template_path.read_text(encoding="utf-8")
        sha = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]

        template = PromptTemplate(
            id=prompt_id,
            version=resolved,
            source=source,
            sha256=sha,
            meta=meta["versions"][resolved],
            jinja_template=self._jinja.from_string(source),
        )

        # Content-hash check: catches in-place edits that didn't bump
        # `current:` or add a new version file. Loud warning, not fatal.
        prior = self._cache.get(cache_key)
        if prior and prior.sha256 != sha:
            logger.warning(
                "Prompt %s@%s changed on disk (sha %s → %s) without a "
                "version bump. Bump _meta.yaml for reproducibility.",
                prompt_id,
                resolved,
                prior.sha256,
                sha,
            )

        self._cache[cache_key] = template
        return template

    def list_versions(self, prompt_id: str) -> dict[str, dict[str, Any]]:
        """The ``versions:`` map of the prompt's ``_meta.yaml``."""
        meta = self.load_meta(prompt_id)
        versions: dict[str, dict[str, Any]] = meta.get("versions", {})
        return versions

    def current_version(self, prompt_id: str) -> str:
        """The ``current:`` version of the prompt's ``_meta.yaml``."""
        current: str = self.load_meta(prompt_id)["current"]
        return current

    def undeclared_variables(
        self, prompt_id: str, version: str | None = None, *, ignore: frozenset[str] = JINJA_BUILTINS
    ) -> list[str]:
        """Variables the template uses (``{{ name``) that the meta's ``variables:`` does not declare, sorted.

        ``version`` defaults to ``current:``. Run it at startup so a template edit that forgot its meta fails then, not on
        the first render. ``ignore`` lists names that need no declaration (Jinja's ``loop`` by default).
        """
        meta = self.load_meta(prompt_id)
        template = self.get(prompt_id, version=version or meta["current"])
        declared = set(meta.get("variables", {}))
        return sorted(set(_VARIABLE_USE.findall(template.source)) - declared - ignore)

    def load_meta(self, prompt_id: str) -> dict[str, Any]:
        """The prompt's parsed ``_meta.yaml`` (read from disk every call); ``current:`` is required."""
        meta_path = self.root / prompt_id.replace(".", "/") / "_meta.yaml"
        if not meta_path.is_file():
            raise FileNotFoundError(f"No _meta.yaml for prompt {prompt_id!r} at {meta_path}")
        data = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "current" not in data:
            raise ValueError(f"{meta_path}: missing 'current' field")
        return data

    # Older name, still used by callers and tests.
    _load_meta = load_meta
