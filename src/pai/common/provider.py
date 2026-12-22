"""PAI's base for providers of outside services: the generic contract plus PAI's key conventions.

The contract, the failover chain, quotas and probes live in the standalone ``pai-providers`` package (``pai_providers``,
PAI-BIP-011); import those from it. This module only adds what is PAI's own: a provider's key is the ``.env`` variable
``<ENV_GROUP>__<NAME>_API_KEY`` (``WEB_SEARCH__BRAVE_API_KEY``) and the missing-key wording points at ``.env`` and the
admin Settings page. Every PAI provider family (maps, web search, generation, OCR, voice) subclasses this one.
"""

from __future__ import annotations

from pai_providers import ServiceProvider as _GenericServiceProvider


class ServiceProvider(_GenericServiceProvider):
    """A provider whose key is set in PAI's ``.env`` as ``<ENV_GROUP>__<NAME>_API_KEY``."""

    def key_env_var(self) -> str:
        """The ``.env`` variable that holds this provider's key (exactly ``<env_group>__<NAME>_API_KEY``)."""
        return f"{self.env_group}__{self.name.upper()}_API_KEY"

    def missing_key_message(self) -> str:
        """The user-facing error when the key is missing: where to set it, or pick another provider."""
        return (
            f"The '{self.name}' {self.kind} provider has no API key. Set it in .env "
            f"({self.key_env_var()}) or pick another provider in Settings."
        )

    def missing_key_detail(self) -> str:
        """The readiness detail (admin Settings and the providers view)."""
        return f"no API key: set {self.key_env_var()} in .env"


__all__ = ["ServiceProvider"]
