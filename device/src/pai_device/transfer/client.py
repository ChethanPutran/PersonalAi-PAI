"""The backend's /transfers API as this device sees it (uses the agent's logged-in HTTP client)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import httpx

HTTP_UNAUTHORIZED = 401


class TransferClient:
    def __init__(self, api: Any) -> None:
        self._api = api  # pai_device.transport.APIClient

    async def _json(self, method: str, url: str, **kw: Any) -> dict[str, Any]:
        r = await self._api._request(method, url, **kw)
        return r.json() if r.content else {}

    async def get(self, tid: str) -> dict[str, Any]:
        return await self._json("GET", f"/transfers/{tid}")

    async def begin(self, tid: str, size: int, sha256: str, filename: str) -> dict[str, Any]:
        return await self._json(
            "POST", f"/transfers/{tid}/begin", json={"size": size, "sha256": sha256, "filename": filename}
        )

    async def put_chunk(self, tid: str, offset: int, data: bytes) -> int:
        r = await self._json(
            "PUT",
            f"/transfers/{tid}/chunk",
            params={"offset": offset},
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        return int(r.get("received", offset + len(data)))

    async def finish(self, tid: str) -> dict[str, Any]:
        return await self._json("POST", f"/transfers/{tid}/finish")

    async def complete(self, tid: str, saved_as: str | None) -> dict[str, Any]:
        return await self._json("POST", f"/transfers/{tid}/complete", json={"saved_as": saved_as})

    async def fail(self, tid: str, reason: str) -> None:
        # best effort: the backend also expires a transfer that goes quiet
        with contextlib.suppress(Exception):
            await self._json("POST", f"/transfers/{tid}/fail", json={"reason": reason[:300]})

    async def download(self, tid: str, offset: int = 0, block: int = 1024 * 1024) -> AsyncIterator[bytes]:
        """Stream the file from ``offset`` (a Range request). Re-logs in once on a 401."""
        for attempt in (0, 1):
            await self._api.ensure_token()
            headers = {
                "Authorization": f"Bearer {self._api.token}",
                **({"Range": f"bytes={offset}-"} if offset else {}),
            }
            if self._api.device_id:
                headers["X-PAI-Device-Id"] = self._api.device_id
            async with self._api._http.stream(
                "GET", f"/transfers/{tid}/download", headers=headers, timeout=httpx.Timeout(30.0, read=120.0)
            ) as r:
                if r.status_code == HTTP_UNAUTHORIZED and attempt == 0:
                    await self._api.login()
                    continue
                r.raise_for_status()
                async for chunk in r.aiter_bytes(block):
                    yield chunk
                return
