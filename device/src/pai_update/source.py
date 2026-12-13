"""Where manifests and artifacts come from. Transport is NOT trusted: everything fetched is verified afterwards
(signature on manifests, sha256+size on artifacts), so a mirror, a proxy or a compromised CDN cannot install anything.

Still defended here: https only, an allow-list of hosts (also checked on every redirect), size caps, resumable
downloads, retry with backoff, and an optional bandwidth limit so a background download never hogs the link.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import urljoin, urlparse

import httpx

from .errors import DownloadError, ManifestError
from .models import Artifact
from .settings import DEFAULT_ALLOWED_HOSTS
from .versioning import Channel

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5
Progress = Callable[[int, int], None]
T = TypeVar("T")


@dataclass
class FetchedManifest:
    raw: bytes
    etag: str | None = None


class ManifestSource(Protocol):
    async def fetch_manifest(self, channel: Channel, etag: str | None = None) -> FetchedManifest | None:
        """The signed channel file, or None when ``etag`` says it has not changed."""

    async def download(self, artifact: Artifact, dest: Path, progress: Progress | None = None) -> Path:
        """Download ``artifact`` to ``dest`` (final path). Integrity is checked by the caller."""


class HttpSource:
    def __init__(
        self,
        base_url: str,
        *,
        allowed_hosts: Iterable[str] = DEFAULT_ALLOWED_HOSTS,
        client: httpx.AsyncClient | None = None,
        rate_limit_kbps: int | None = None,
        attempts: int = 4,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        user_agent: str = "pai-updater/1",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.allowed_hosts = frozenset(h.lower() for h in allowed_hosts)
        self._client = client
        self._own_client = client is None
        self.rate_limit_kbps = rate_limit_kbps
        self.attempts = max(1, attempts)
        self._sleep = sleep
        self.user_agent = user_agent

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=False)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._own_client:
            await self._client.aclose()
            self._client = None

    def check_url(self, url: str) -> None:
        u = urlparse(url)
        if u.scheme != "https" or not u.hostname:
            raise DownloadError(f"refusing non-https url: {url}")
        if u.hostname.lower() not in self.allowed_hosts:
            raise DownloadError(f"host {u.hostname} is not in the allowed update hosts")

    async def _get(self, url: str, headers: dict) -> httpx.Response:
        """GET with manual, re-validated redirects. The caller closes the response."""
        for _ in range(MAX_REDIRECTS + 1):
            self.check_url(url)
            req = self._http().build_request("GET", url, headers={"User-Agent": self.user_agent, **headers})
            resp = await self._http().send(req, stream=True)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                await resp.aclose()
                url = urljoin(url, resp.headers["location"])
                continue
            return resp
        raise DownloadError("too many redirects")

    async def _with_retries(self, op: Callable[[], Awaitable[T]]) -> T:
        last: Exception | None = None
        for i in range(self.attempts):
            try:
                return await op()
            except (httpx.TransportError, _Retryable) as exc:
                last = exc
                if i + 1 < self.attempts:
                    delay = min(30.0, 2**i) * (0.5 + random.random())
                    if isinstance(exc, _Retryable) and exc.retry_after:
                        delay = max(delay, min(exc.retry_after, 120.0))
                    await self._sleep(delay)
        raise DownloadError(f"download failed after {self.attempts} attempts: {last}") from last

    # ---- manifest -------------------------------------------------------------------------------
    async def fetch_manifest(self, channel: Channel, etag: str | None = None) -> FetchedManifest | None:
        url = f"{self.base_url}/{channel.value}.json"
        headers = {"If-None-Match": etag} if etag else {}

        async def once() -> FetchedManifest | None:
            resp = await self._get(url, headers)
            try:
                if resp.status_code == HTTPStatus.NOT_MODIFIED:
                    return None
                if resp.status_code == HTTPStatus.NOT_FOUND:
                    raise ManifestError(f"no {channel.value} manifest has been published yet ({url})")
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise _Retryable(f"HTTP {resp.status_code}", _retry_after(resp))
                if resp.status_code != HTTPStatus.OK:
                    raise DownloadError(f"HTTP {resp.status_code} for {url}")
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_MANIFEST_BYTES:
                        raise ManifestError("manifest is too large")
                return FetchedManifest(bytes(buf), resp.headers.get("etag"))
            finally:
                await resp.aclose()

        return await self._with_retries(once)

    # ---- artifacts ------------------------------------------------------------------------------
    async def download(self, artifact: Artifact, dest: Path, progress: Progress | None = None) -> Path:
        self.check_url(artifact.url)  # fail before touching the disk
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        expected = artifact.size

        async def once() -> None:
            have = part.stat().st_size if part.exists() else 0
            if have > expected:
                part.unlink()
                have = 0
            headers = {"Range": f"bytes={have}-"} if have else {}
            resp = await self._get(artifact.url, headers)
            try:
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise _Retryable(f"HTTP {resp.status_code}", _retry_after(resp))
                if resp.status_code == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE and have == expected:
                    return
                if resp.status_code == HTTPStatus.OK:
                    have = 0  # server ignored Range: start over
                elif resp.status_code != HTTPStatus.PARTIAL_CONTENT:
                    raise DownloadError(f"HTTP {resp.status_code} for {artifact.url}")
                started, written = time.monotonic(), 0
                with open(part, "ab" if have else "wb") as fh:
                    async for chunk in resp.aiter_bytes(64 * 1024):
                        have += len(chunk)
                        if have > expected:  # never trust Content-Length: the SIGNED size is the cap
                            raise DownloadError("download is larger than the signed size")
                        fh.write(chunk)
                        written += len(chunk)
                        if progress:
                            progress(have, expected)
                        if self.rate_limit_kbps:
                            ahead = written / (self.rate_limit_kbps * 1024) - (time.monotonic() - started)
                            if ahead > 0:
                                await self._sleep(ahead)
                    fh.flush()
                    os.fsync(fh.fileno())
            finally:
                await resp.aclose()

        await self._with_retries(once)
        if part.stat().st_size != expected:
            raise DownloadError(f"incomplete download ({part.stat().st_size} of {expected} bytes)")
        os.replace(part, dest)
        return dest


class _Retryable(Exception):
    def __init__(self, msg: str, retry_after: float | None = None) -> None:
        super().__init__(msg)
        self.retry_after = retry_after


def _retry_after(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers.get("retry-after", ""))
    except ValueError:
        return None


class CallbackManifestSource(HttpSource):
    """Manifests come from somewhere else (e.g. the PAI backend relays the signed file); artifacts still come from
    their signed URLs. Useful behind a firewall or to spare GitHub one request per device."""

    def __init__(
        self,
        fetch: Callable[[Channel, str | None], Awaitable[FetchedManifest | None]],
        base_url: str = "https://localhost",
        **kw: Any,
    ) -> None:
        super().__init__(base_url, **kw)
        self._fetch = fetch

    async def fetch_manifest(self, channel: Channel, etag: str | None = None) -> FetchedManifest | None:
        return await self._fetch(channel, etag)
