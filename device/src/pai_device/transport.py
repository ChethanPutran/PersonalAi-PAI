"""HTTP + WebSocket transport to the PAI backend.

The HTTP client logs in with email/password, caches the JWT, and
transparently re-logs in when the token is close to expiry (proactive)
or when a request returns 401 (reactive). The WebSocket client borrows
the API client's current token on every (re)connect, so a rotated
token is picked up automatically.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import websockets
from websockets.protocol import State

_JWT_PARTS = 3  # header.payload.signature

API_PREFIX = "/api/v1"  # the backend's REST prefix (this package never imports the backend)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def token_expired(token: str, leeway: float = 60.0) -> bool:
    """
    Return True if the JWT is expired, unparseable, has no `exp`, or
    expires within `leeway` seconds. We never trust a token that's about
    to expire — refreshing early is cheap, and clock skew is real.
    """
    try:
        parts = token.split(".")
        if len(parts) != _JWT_PARTS:
            return True
        payload_b64 = parts[1]
        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + padding))
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)):
            return True
        return time.time() > (float(exp) - leeway)
    except Exception:  # noqa: BLE001 - an undecodable token counts as expired
        return True


# ---------------------------------------------------------------------------
# APIClient
# ---------------------------------------------------------------------------



def bearer_headers(token: str) -> dict[str, str]:
    """The header a WebSocket sends its credential in (the backend reads it before any ``?token=``)."""
    return {"Authorization": f"Bearer {token}"}


async def connect_with_bearer(url: str, token: str, **kwargs: Any) -> websockets.asyncio.client.ClientConnection:
    """``websockets.connect`` with the credential as an ``Authorization`` header: ``additional_headers`` on the
    asyncio client (websockets 14+), ``extra_headers`` on the legacy one that older installs may still have."""
    try:
        return await websockets.connect(url, additional_headers=bearer_headers(token), **kwargs)
    except TypeError as err:
        if "additional_headers" not in str(err):
            raise
        return await websockets.connect(url, extra_headers=bearer_headers(token), **kwargs)

class APIClient:
    """Async wrapper over the backend's REST surface, with auto-login."""

    def __init__(
        self,
        base_url: str,
        email: str | None = None,
        password: str | None = None,
        *,
        enroll_token: str | None = None,
        token_file: Path | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._email = email
        self._password = password
        # Device-credential mode (a PAI-managed container): no account password. The single-use enrollment
        # token is traded for a device-scoped token that is saved in ``token_file`` and refreshed before it
        # expires. The id of the device the credential belongs to is ``enrolled_device_id``.
        self._enroll_token = enroll_token
        self._token_file = Path(token_file) if token_file else None
        self.enrolled_device_id: str | None = None
        self._token: str | None = None
        self._user_id: str | None = None
        # Sent as X-PAI-Device-Id on every call so the backend can tell "this device acting on
        # itself" (local) from "acting on another device" (needs that device's opt-in).
        self.device_id: str | None = None

        # No default Authorization header — we set it per request so
        # rotated tokens are always used.
        self._http = httpx.AsyncClient(base_url=self._base, timeout=30.0)

        # Serialize concurrent logins. If two coroutines both detect an
        # expired token simultaneously, only one hits /auth/login.
        self._login_lock = asyncio.Lock()

    @property
    def user_id(self) -> str | None:
        return self._user_id

    # ------------------------------------------------------------------
    # Token management
    # ------------------------------------------------------------------

    @property
    def token(self) -> str | None:
        return self._token

    @property
    def device_mode(self) -> bool:
        """True when signing in with a device credential instead of an account password."""
        return not (self._email and self._password)

    def _read_saved_token(self) -> str | None:
        try:
            return self._token_file.read_text().strip() if self._token_file else None
        except OSError:
            return None

    def _save_token(self, token: str) -> None:
        if not self._token_file:
            return
        self._token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._token_file.with_name(self._token_file.name + ".tmp")
        tmp.write_text(token)
        tmp.chmod(0o600)
        tmp.replace(self._token_file)

    async def _device_login(self, retries: int, delay: float) -> str:
        """Refresh the saved device token if it still works, else spend the enrollment token (once)."""
        saved = self._token or self._read_saved_token()
        attempts = []
        if saved and not token_expired(saved, leeway=0):
            attempts.append(("/devices/token/refresh", None, saved))
        if self._enroll_token:
            attempts.append(("/devices/enroll", {"enroll_token": self._enroll_token}, None))
        if not attempts:
            raise RuntimeError(
                "No usable credential: the device token is missing or expired and there is no enrollment token "
                "(PAI_ENROLL_TOKEN). Get a new sign-in code on the web page Settings > Devices; for a PAI cloud server, "
                "start it again from the app."
            )
        last_error: Exception | None = None
        for path, body, bearer in attempts:
            for attempt in range(1, retries + 1):
                try:
                    r = await self._http.post(
                        path,
                        json=body or {},
                        timeout=httpx.Timeout(10.0),
                        headers={"Authorization": f"Bearer {bearer}"} if bearer else {},
                    )
                except httpx.RequestError as e:
                    last_error = e
                    logger.warning(
                        "Device sign-in %s: cannot reach the backend (%s), attempt %d/%d",
                        path,
                        type(e).__name__,
                        attempt,
                        retries,
                    )
                    if attempt < retries:
                        await asyncio.sleep(delay)
                    continue
                if r.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR or r.status_code == HTTPStatus.TOO_MANY_REQUESTS:
                    last_error = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
                    logger.warning("Device sign-in %s: HTTP %s, attempt %d/%d", path, r.status_code, attempt, retries)
                    if attempt < retries:
                        await asyncio.sleep(delay)
                    continue
                if r.status_code >= HTTPStatus.BAD_REQUEST:  # permanent: try the next credential
                    last_error = RuntimeError(f"{path} rejected ({r.status_code}): {r.text[:200]}")
                    logger.warning("Device sign-in: %s", last_error)
                    break
                data = r.json()
                token = data.get("access_token")
                if not token:
                    raise RuntimeError(f"{path} response missing access_token")
                self._token, self._user_id = token, data.get("user_id")
                self.enrolled_device_id = data.get("device_id")
                self._enroll_token = None  # spent
                self._save_token(token)
                logger.info("Signed in with a device credential for device %s", self.enrolled_device_id)
                return token
        raise RuntimeError(f"Device sign-in failed: {last_error}") from last_error

    async def login(self, retries: int = 30, delay: float = 2.0) -> str:
        """Force a fresh login. Returns the access token.

        Retries on transient failures:
        • Connection refused / timeouts / network errors
        • HTTP 5xx (backend not ready or crashed)
        • HTTP 429 (rate-limited)

        Fails immediately (no retry) on 4xx other than 429 — a wrong
        password or malformed payload will not succeed by waiting.

        Raises `RuntimeError` on both permanent and exhausted-retry failures
        so callers have a single, predictable exception type to catch.
        """
        async with self._login_lock:
            if self.device_mode:
                return await self._device_login(retries, delay)
            logger.info("Logging in as %s", self._email)
            last_error: Exception | None = None

            for attempt in range(1, retries + 1):
                # ── 1. Network call ──
                try:
                    r = await self._http.post(
                        "/auth/login",
                        json={"email": self._email, "password": self._password},
                        timeout=httpx.Timeout(10.0),
                    )
                except httpx.RequestError as e:
                    # ConnectError, ConnectTimeout, ReadTimeout,
                    # RemoteProtocolError, NetworkError, …
                    last_error = e
                    if attempt == retries:
                        break
                    logger.warning(
                        "Login attempt %d/%d failed (%s) — retrying in %.1fs",
                        attempt,
                        retries,
                        type(e).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                # ── 2. Permanent failures: fail fast ──
                if (
                    HTTPStatus.BAD_REQUEST <= r.status_code < HTTPStatus.INTERNAL_SERVER_ERROR
                    and r.status_code != HTTPStatus.TOO_MANY_REQUESTS
                ):
                    body = r.text[:300]
                    logger.error(
                        "Login rejected (%s): %s",
                        r.status_code,
                        body,
                    )
                    raise RuntimeError(f"Login rejected ({r.status_code}): {body}")

                # ── 3. Transient failures: retry ──
                if r.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR or r.status_code == HTTPStatus.TOO_MANY_REQUESTS:
                    last_error = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
                    if attempt == retries:
                        break
                    logger.warning(
                        "Login attempt %d/%d: HTTP %s — retrying in %.1fs",
                        attempt,
                        retries,
                        r.status_code,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                # ── 4. Success (2xx): parse and return ──
                try:
                    data = r.json()
                except ValueError as e:
                    raise RuntimeError(f"Login returned non-JSON body: {r.text[:300]}") from e

                if data.get("two_factor_required"):
                    # The account uses two-step verification: a device cannot type a code, so it must be added with
                    # a device enrollment token instead of the owner's password (never retried; never logs the body).
                    logger.error("Login needs a two-step code: add this device with an enrollment token instead")
                    raise RuntimeError(
                        "This account uses two-step verification, so this device cannot sign in with a password. "
                        "Get a sign-in code on the web page Settings > Devices and start it with PAI_ENROLL_TOKEN=<code>."
                    )
                token = data.get("access_token")
                if not token:
                    raise RuntimeError(f"Login response missing access_token: {data!r}")

                self._token = token
                self._user_id = data.get("user_id")
                logger.info(
                    "Logged in as %s (admin=%s)",
                    data.get("email"),
                    data.get("is_admin", False),
                )
                return token

            # ── All attempts exhausted (only reachable via transient errors) ──
            raise RuntimeError(f"Login failed after {retries} attempts: {last_error}") from last_error

    async def ensure_token(self) -> str:
        """Return a valid token, logging in if the current one is missing/expired."""
        # A device token lasts days: renew it when a day is left, not in its last minute.
        leeway = 86400.0 if self.device_mode and self._token else 60.0
        if self._token is None or token_expired(self._token, leeway=leeway):
            return await self.login()
        return self._token

    # ------------------------------------------------------------------
    # Request helper — retries once on 401 after re-login
    # ------------------------------------------------------------------

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        await self.ensure_token()

        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = f"Bearer {self._token}"
        if self.device_id:
            headers["X-PAI-Device-Id"] = self.device_id

        r = await self._http.request(method, url, headers=headers, **kwargs)
        if r.status_code == HTTPStatus.UNAUTHORIZED:
            logger.info("401 on %s %s — re-logging in and retrying", method, url)
            await self.login()
            headers["Authorization"] = f"Bearer {self._token}"
            r = await self._http.request(method, url, headers=headers, **kwargs)

        r.raise_for_status()
        return r

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------
    # Devices
    # ------------------------------------------------------------------

    async def register(self, payload: dict[str, Any]) -> dict[str, Any]:
        r = await self._request("POST", "/devices/register", json=payload)
        return r.json()

    async def heartbeat(self, device_id: str, extra: dict[str, Any] | None = None) -> None:
        # ``extra`` carries the optional ``resources`` / ``profile`` figures (only while the owner shares them).
        await self._request("POST", f"/devices/{device_id}/heartbeat", json=extra or {})

    # ------------------------------------------------------------------
    # Plugin registry
    # ------------------------------------------------------------------

    async def fetch_plugin_info(self, plugin_id: str, version: str | None = None) -> dict[str, Any]:
        """``GET /plugins/{id}[?version=]``: one catalog entry (with ``packageUrl``/``checksum``)."""
        params = {"version": version} if version else None
        r = await self._request("GET", f"/plugins/{plugin_id}", params=params)
        return r.json()

    @staticmethod
    def version_entry(info: dict[str, Any]) -> dict[str, Any]:
        """Per-version install data from a catalog entry: ``artifacts`` (platform -> package URL)
        and ``sha256`` (platform -> checksum), one key per platform the entry targets."""
        platforms = list((info.get("platforms") or {}).keys())
        url, sha = info.get("packageUrl"), info.get("checksum")
        if sha:  # the backend sends "sha256:<hex>"; hashes here are bare hex
            sha = sha.removeprefix("sha256:").lower()
        return {
            "artifacts": {p: url for p in platforms if url},
            "sha256": {p: sha for p in platforms if sha},
        }

    async def fetch_index(self) -> dict[str, Any]:
        """Registry index built from ``GET /plugins/catalog``.

        Shape: ``{"plugins": [{id, name, latest, versions: {ver: {artifacts, sha256}}}]}``.
        The catalog lists, per device of this user, the newest runnable version of each plugin,
        so ``versions`` holds those versions only; use :meth:`fetch_plugin_info` for another one.
        """
        r = await self._request("GET", "/plugins/catalog")
        merged: dict[str, dict[str, Any]] = {}
        for entries in (r.json() or {}).values():
            for info in entries:
                if not info.get("compatible", True):
                    continue
                entry = merged.setdefault(
                    info["id"],
                    {
                        "id": info["id"],
                        "name": info.get("name"),
                        "latest": info["version"],
                        "versions": {},
                    },
                )
                v = entry["versions"].setdefault(info["version"], {"artifacts": {}, "sha256": {}})
                data = self.version_entry(info)
                v["artifacts"].update(data["artifacts"])
                v["sha256"].update(data["sha256"])
        return {"plugins": list(merged.values())}

    async def fetch_manifest(self, plugin_id: str, version: str) -> dict[str, Any]:
        r = await self._request(
            "GET",
            f"/plugins/{plugin_id}/manifest.json",
            params={"version": version},
        )
        return r.json()

    async def download_artifact(self, package_url: str, dest: Path) -> Path:
        """Stream a plugin package (``packageUrl`` from the catalog) to ``dest``.

        A backend-relative URL (``/api/v1/plugins/artifacts/...``) is fetched with our token; an
        absolute one (e.g. a presigned S3 URL) is fetched as is, never with our credentials.
        """
        if package_url.startswith("file:"):
            raise RuntimeError(f"cannot download a file:// package over HTTP: {package_url}")
        own = not package_url.startswith(("http://", "https://"))
        url = package_url.removeprefix(API_PREFIX) if own else package_url
        if own:
            await self.ensure_token()

        dest.parent.mkdir(parents=True, exist_ok=True)

        async def _stream() -> None:
            headers = {"Authorization": f"Bearer {self._token}"} if own else {}
            async with self._http.stream("GET", url, headers=headers) as r:
                r.raise_for_status()
                with dest.open("wb") as f:
                    async for chunk in r.aiter_bytes():
                        f.write(chunk)

        try:
            await _stream()
        except httpx.HTTPStatusError as exc:
            if own and exc.response.status_code == HTTPStatus.UNAUTHORIZED:
                await self.login()
                await _stream()
            else:
                raise
        return dest

    async def list_plugins(
        self,
        user_id: str | None = None,
        platform: str | None = None,
        architecture: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if user_id:
            params["user_id"] = user_id
        if platform:
            params["platform"] = platform
        if architecture:
            params["architecture"] = architecture
        r = await self._request("GET", "/plugins", params=params)
        return r.json()

    async def get_plugin(self, plugin_id: str) -> dict[str, Any]:
        r = await self._request("GET", f"/plugins/{plugin_id}")
        return r.json()

    async def install_plugin(
        self,
        plugin_id: str,
        device_id: str,
        version: str | None = None,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"device_id": device_id}
        if version:
            body["version"] = version
        if config is not None:
            body["config"] = config
        r = await self._request(
            "POST",
            f"/plugins/{plugin_id}/install",
            json=body,
        )
        return r.json()

    async def enable_plugin(self, plugin_id: str, device_id: str | None = None) -> dict[str, Any]:
        body = {"device_id": device_id} if device_id else {}
        r = await self._request("POST", f"/plugins/{plugin_id}/enable", json=body)
        return r.json()

    async def disable_plugin(self, plugin_id: str, device_id: str | None = None) -> dict[str, Any]:
        body = {"device_id": device_id} if device_id else {}
        r = await self._request("POST", f"/plugins/{plugin_id}/disable", json=body)
        return r.json()

    async def get_catalog(self, platform: str, architecture: str) -> dict[str, Any]:
        r = await self._request(
            "GET",
            "/plugins/catalog",
            params={"platform": platform, "architecture": architecture},
        )
        return r.json()

    async def plugin_system_status(self) -> dict[str, Any]:
        r = await self._request("GET", "/plugins/system/status")
        return r.json()

    # ------------------------------------------------------------------
    # Device plugin state
    # ------------------------------------------------------------------

    async def list_installed(self, device_id: str) -> dict[str, Any]:
        r = await self._request("GET", f"/plugins/device/{device_id}/installed")
        return r.json()

    async def reconcile(self, device_id: str, plugins: list[dict[str, Any]]) -> dict[str, Any]:
        r = await self._request(
            "POST",
            f"/plugins/device/{device_id}/reconcile",
            json={"plugins": plugins},
        )
        return r.json()

    async def report_install(self, plugin_id: str, body: dict[str, Any]) -> None:
        await self._request(
            "POST",
            f"/plugins/{plugin_id}/report-install",
            json=body,
        )

    async def report_uninstall(self, plugin_id: str, body: dict[str, Any]) -> None:
        await self._request(
            "POST",
            f"/plugins/{plugin_id}/report-uninstall",
            json=body,
        )

    async def uninstall_plugin(self, plugin_id: str, device_id: str) -> dict[str, Any]:
        r = await self._request(
            "POST",
            f"/plugins/{plugin_id}/uninstall",
            json={"device_id": device_id},
        )
        return r.json()

    async def invoke_capability(
        self,
        device_id: str,
        capability: str,
        parameters: dict[str, Any] | None = None,
        timeout: float = 60.0,
        wait_seconds: float | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """``POST /devices/{id}/invoke``: run a capability through the real pipeline.

        200 = finished (``ok``/``result``/``error``); 202 = ``awaiting_confirmation`` with the
        ``confirmation`` details (approve with :meth:`confirm_task`). ``wait_seconds`` is how long
        the server waits for the result before answering (it caps it at 120).
        """
        body: dict[str, Any] = {
            "capability": capability,
            "parameters": parameters or {},
            "timeout_seconds": timeout,
            "wait_seconds": min(timeout, 120.0) if wait_seconds is None else wait_seconds,
        }
        if session_id:
            body["session_id"] = session_id
        r = await self._request(
            "POST",
            f"/devices/{device_id}/invoke",
            json=body,
            timeout=body["wait_seconds"] + 15.0,  # httpx timeout must exceed the server's wait
        )
        return r.json()

    # ------------------------------------------------------------------
    # Generic JSON + SSE (used by the CLI's account / chat commands)
    # ------------------------------------------------------------------

    async def request_json(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Authenticated call returning the decoded JSON body (``None`` for an empty one)."""
        kwargs: dict[str, Any] = {}
        if json is not None:
            kwargs["json"] = json
        if params:
            kwargs["params"] = {k: v for k, v in params.items() if v is not None}
        if timeout is not None:
            kwargs["timeout"] = timeout
        r = await self._request(method, path, **kwargs)
        return r.json() if r.content else None

    async def sse(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """Stream a Server-Sent-Events response as ``(event, data)`` pairs, as they arrive.

        No read timeout (a reply can take a while; the server sends keep-alives). A 401 before
        the first byte re-logs in once. Errors raise ``httpx.HTTPStatusError`` with the body read,
        so callers can show the server's own message.
        """
        await self.ensure_token()
        timeout = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=None)
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self._token}", "Accept": "text/event-stream"}
            if self.device_id:
                headers["X-PAI-Device-Id"] = self.device_id
            async with self._http.stream(
                method,
                path,
                headers=headers,
                json=json,
                params={k: v for k, v in (params or {}).items() if v is not None} or None,
                timeout=timeout,
            ) as r:
                if r.status_code == HTTPStatus.UNAUTHORIZED and attempt == 1:
                    await r.aread()
                    await self.login()
                    continue
                if r.status_code >= HTTPStatus.BAD_REQUEST:
                    await r.aread()
                    r.raise_for_status()
                async for item in iter_sse(r.aiter_lines()):
                    yield item
                return

    # ------------------------------------------------------------------
    # Account / settings / operations / tasks (thin wrappers over request_json)
    # ------------------------------------------------------------------

    async def get_profile(self) -> dict[str, Any]:
        return await self.request_json("GET", "/account/profile")

    async def update_profile(self, **fields: Any) -> dict[str, Any]:
        return await self.request_json("PATCH", "/account/profile", json=fields)

    async def change_password(self, current: str, new: str) -> dict[str, Any]:
        return await self.request_json(
            "POST", "/account/password", json={"current_password": current, "new_password": new}
        )

    async def account_devices(self) -> dict[str, Any]:
        return await self.request_json("GET", "/account/devices")

    async def account_plugins(self) -> dict[str, Any]:
        return await self.request_json("GET", "/account/plugins")

    async def get_plugin_config(self, device_id: str, plugin_id: str) -> dict[str, Any]:
        return await self.request_json("GET", f"/plugins/device/{device_id}/{plugin_id}/config")

    async def set_plugin_config(self, device_id: str, plugin_id: str, values: dict[str, Any]) -> dict[str, Any]:
        return await self.request_json(
            "PUT", f"/plugins/device/{device_id}/{plugin_id}/config", json={"values": values}
        )

    async def get_remote_access(self, device_id: str) -> dict[str, Any]:
        return await self.request_json("GET", f"/devices/{device_id}/remote-access")

    async def set_remote_access(
        self,
        device_id: str,
        *,
        install: bool | None = None,
        invoke: bool | None = None,
    ) -> dict[str, Any]:
        body = {k: v for k, v in (("allow_remote_install", install), ("allow_remote_invoke", invoke)) if v is not None}
        return await self.request_json("PUT", f"/devices/{device_id}/remote-access", json=body)

    async def get_operation(self, operation_id: str) -> dict[str, Any]:
        return await self.request_json("GET", f"/plugins/operations/{operation_id}")

    async def list_operations(
        self,
        *,
        device_id: str | None = None,
        plugin_id: str | None = None,
        active: bool = False,
        limit: int = 50,
    ) -> dict[str, Any]:
        return await self.request_json(
            "GET",
            "/plugins/operations",
            params={
                "device_id": device_id,
                "plugin_id": plugin_id,
                "active": "true" if active else None,
                "limit": limit,
            },
        )

    async def get_task(self, task_id: str) -> dict[str, Any]:
        return await self.request_json("GET", f"/tasks/{task_id}")

    async def confirm_task(self, task_id: str, scope: str = "once") -> dict[str, Any]:
        """Approve a task waiting for confirmation. The server decides which scopes it allows."""
        return await self.request_json("POST", f"/tasks/{task_id}/confirm", json={"scope": scope})

    async def deny_task(self, task_id: str) -> dict[str, Any]:
        return await self.request_json("POST", f"/tasks/{task_id}/deny")


async def iter_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, Any]]:
    """Parse ``text/event-stream`` lines into ``(event, data)``. ``data`` is JSON-decoded when it
    is JSON, else the raw string; comments (keep-alives) and ``id:``/``retry:`` lines are skipped."""
    event, data = "message", []
    async for line in lines:
        if line == "":
            if data:
                raw = "\n".join(data)
                try:
                    payload: Any = json.loads(raw)
                except ValueError:
                    payload = raw
                yield event, payload
            event, data = "message", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip() or "message"
        elif line.startswith("data:"):
            data.append(line[5:][1:] if line[5:6] == " " else line[5:])
    if data:  # stream ended without a trailing blank line
        raw = "\n".join(data)
        try:
            yield event, json.loads(raw)
        except ValueError:
            yield event, raw


# ---------------------------------------------------------------------------
# WSClient
# ---------------------------------------------------------------------------
class WSClient:
    """
    Reconnecting WebSocket client.

    Accepts the `APIClient` so it can pull the current token on every
    (re)connect. That means a rotated token — or a fresh login after
    the backend closed us with 4401 — is automatically used the next
    time we connect.
    """

    def __init__(self, ws_base: str, api_client: APIClient) -> None:
        self._base = ws_base.rstrip("/")
        self._api = api_client
        self._ws: websockets.asyncio.client.ClientConnection | None = None
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        # Updated to use the new State-based check for websockets 14+
        return self._ws is not None and self._ws.state is State.OPEN

    async def connect(self, device_id: str) -> None:
        token = await self._api.ensure_token()
        # The credential goes in a header, never in the URL, where proxies and access logs keep it (ISS-0442).
        url = f"{self._base}/devices/{device_id}/ws"
        self._ws = await connect_with_bearer(url, token, ping_interval=None, max_size=16 * 1024 * 1024)
        logger.info("WS connected: device=%s", device_id)

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception as exc:  # noqa: BLE001 - closing a dead socket may fail; it is dropped anyway
                logger.debug("websocket close failed: %s", exc)
            self._ws = None

    async def send(self, payload: dict[str, Any]) -> None:
        if not self.connected:
            raise RuntimeError("WebSocket not connected")
        async with self._send_lock:
            await self._ws.send(json.dumps(payload))

    async def recv(self) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("WebSocket not connected")
        raw = await self._ws.recv()
        return json.loads(raw)
