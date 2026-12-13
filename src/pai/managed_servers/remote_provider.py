"""``ServerProvider`` that asks the ``pai-provisioner`` sidecar (the only holder of the Docker socket) to do the work."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import httpx

from .provider import ContainerSpec, ContainerState, ProviderError

HTTP_ERROR_STATUS = 400  # first status code that counts as an error


class RemoteProvider:
    name = "docker"  # what runs the containers; recorded on the server row

    def __init__(self, url: str, token: str, *, client: httpx.AsyncClient | None = None) -> None:
        if not token:
            raise ProviderError("PAI_PROVISIONER_TOKEN is not set")
        self._http = client or httpx.AsyncClient(base_url=url.rstrip("/"), timeout=httpx.Timeout(120.0, connect=5.0))
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = await self._http.request(method, path, headers=self._headers, **kw)
        except httpx.HTTPError as exc:
            raise ProviderError("The server provisioner is not reachable. Try again in a moment.") from exc
        if r.status_code >= HTTP_ERROR_STATUS:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            raise ProviderError(str(detail or f"the provisioner answered {r.status_code}")[:300])
        data: dict[str, Any] = r.json()
        return data

    async def start(self, spec: ContainerSpec) -> None:
        await self._call("POST", "/v1/containers", json=asdict(spec))

    async def stop(self, container: str) -> None:
        await self._call("POST", f"/v1/containers/{container}/stop")

    async def destroy(self, container: str, volume: str) -> None:
        await self._call("DELETE", f"/v1/containers/{container}", params={"volume": volume})

    async def state(self, container: str) -> ContainerState:
        return ContainerState(str((await self._call("GET", f"/v1/containers/{container}/state"))["state"]))

    async def logs(self, container: str, tail: int = 100) -> str:
        return str((await self._call("GET", f"/v1/containers/{container}/logs", params={"tail": tail}))["logs"])

    async def sandbox(self) -> str | None:
        sandbox: str | None = (await self._call("GET", "/v1/info")).get("sandbox")
        return sandbox

    async def aclose(self) -> None:
        await self._http.aclose()
