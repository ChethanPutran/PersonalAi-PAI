"""Glue between the document index, the user's devices and their files-plugin settings."""

from __future__ import annotations

from typing import Any

from pai.documents.index import FILES_PLUGIN_IDS, SERVER_DEVICE_ID, DocumentIndex, policy_from_effective
from pai.observability.decorators import traced
from pai.security.remote_access import remote_access_denial


class DocumentService:
    def __init__(self, index: DocumentIndex, plugin_manager: Any, device_manager: Any, uploads: Any = None) -> None:
        self.index = index
        self.uploads = uploads  # DocumentUploads: files the user uploaded to the backend
        self.plugins = plugin_manager
        self.devices = device_manager

    async def files_plugin_id(self, device_id: str) -> str | None:
        installed = {p["plugin_id"] for p in await self.plugins.list_device_plugins(device_id) if p.get("is_installed")}
        return next((pid for pid in FILES_PLUGIN_IDS if pid in installed), None)

    async def policy_for(self, device_id: str) -> dict[str, Any] | None:
        """The device's CURRENT path policy, or None when the files plugin is missing or indexing is off."""
        pid = await self.files_plugin_id(device_id)
        if pid is None:
            return None
        state = await self.plugins.get_device_config(device_id, pid)
        return policy_from_effective(state.get("effective") or {})

    async def search_policies(
        self, user_id: str, source_device_id: str | None, device_id: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Devices this request may search: the user's own, indexing on, and (acting from another device or
        the web/an agent) the target's "allow remote plugin use" switch on."""
        out: dict[str, dict[str, Any]] = {}
        candidates: list[str] = [device_id] if device_id else [d.id for d in await self.devices.list_devices(user_id)]
        for did in candidates:
            if (
                await remote_access_denial(
                    self.devices,
                    user_id=user_id,
                    target_device_id=did,
                    source_device_id=source_device_id,
                    kind="invoke",
                )
                is not None
            ):
                continue
            policy = await self.policy_for(did)
            if policy is not None:
                out[did] = policy
        if self.uploads is not None and device_id in (None, SERVER_DEVICE_ID):
            out[SERVER_DEVICE_ID] = {}  # the user's own uploads: no device, no folder boundary, always theirs
        return out

    @traced(
        "document.search",
        attrs=lambda self, user_id, query, *, source_device_id=None, limit=5, **k: {
            "limit": limit,
            "query_chars": len(query or ""),
        },
        result=lambda out: {"result_count": len(out.get("results", out)) if isinstance(out, dict) else len(out)},
    )
    async def search(
        self, user_id: str, query: str, *, source_device_id: str | None, limit: int = 5, device_id: str | None = None
    ) -> list[dict[str, Any]]:
        policies = await self.search_policies(user_id, source_device_id, device_id)
        found: list[dict[str, Any]] = await self.index.search(user_id, query, limit=limit, policies=policies)
        return found
