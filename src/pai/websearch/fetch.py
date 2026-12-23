"""Fetch a web page FROM THE SERVER for ``web.get_page_metadata`` / ``web.resolve_url``.

The URL is chosen by the user or the model, so this is an SSRF surface. Rules: http(s) only, no credentials in the URL,
every hop (the first URL and each redirect) must resolve ONLY to public addresses (loopback, private, link-local, metadata,
multicast and reserved ranges are refused), at most MAX_REDIRECTS hops, a hard byte cap and a timeout. Redirects are followed
by hand so each hop is checked.

The connection goes to the very address that was checked (``PinnedPublicTransport``): the name is resolved once per hop, every
address it gives must be public, and the request is sent to that IP with the Host header and the TLS server name kept as the
name. A hostile DNS server answering "public" for the check and "private" for the connection (DNS rebinding, ISS-0432) can
therefore no longer reach an internal address. Keep the backend's egress firewall as a second layer anyway.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from pai_trace.outbound import host_of
from pai_trace.tracer import get_tracer

MAX_REDIRECTS = 5
MAX_BYTES = 512 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; PAI-link-reader)"


class FetchError(RuntimeError):
    """The URL was refused or could not be read. The message is safe to show the user."""


_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # well-known prefix: the last 4 bytes are an IPv4 address


def is_public_address(ip: str) -> bool:
    """True only for an address that is global unicast; a NAT64 address is judged by the IPv4 inside it."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr in _NAT64:
        addr = ipaddress.IPv4Address(addr.packed[-4:])  # 64:ff9b::7f00:1 is 127.0.0.1 behind a NAT64 gateway
    return addr.is_global and not addr.is_multicast


Resolve = Callable[[str, int], Awaitable[list[str]]]


async def resolve_host(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to (one DNS lookup); a literal IP is returned as is."""
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(i[4][0]) for i in infos})


async def public_address(host: str, port: int, resolve: Resolve | None = None) -> str:
    """The address to connect to for ``host``: resolved ONCE, every answer must be public, else ``FetchError``.

    Connect to the returned address (never to the name again): resolving twice is what DNS rebinding exploits."""
    try:
        addrs = await (resolve or resolve_host)(host, port)
    except OSError:
        raise FetchError(f"The address '{host}' could not be found.") from None
    if not addrs or not all(is_public_address(a) for a in addrs):
        raise FetchError("That link points to a private or internal address, so it is not opened.")
    return addrs[0]


class PinnedPublicTransport(httpx.AsyncBaseTransport):
    """http(s) to public addresses only, sent to the address that was checked.

    Each request (so each redirect hop, since redirects are followed by hand) resolves the name once, refuses it unless every
    address is public, and sends the request to that IP. The Host header keeps the name and so does the TLS server name
    (``sni_hostname``), so virtual hosts and certificates work as before."""

    def __init__(self, *, network: httpx.AsyncBaseTransport | None = None, resolve: Resolve | None = None) -> None:
        self._network = network or httpx.AsyncHTTPTransport()
        self._resolve = resolve

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send it to the checked address, or fail like an address nobody answers at."""
        url = request.url
        if url.scheme not in ("http", "https") or not url.host:
            raise httpx.ConnectError("only http and https", request=request)
        try:
            address = await public_address(url.host, url.port or (443 if url.scheme == "https" else 80), self._resolve)
        except FetchError as err:
            raise httpx.ConnectError("not a public address", request=request) from err
        pinned = httpx.Request(
            request.method,
            url.copy_with(host=address),
            headers=request.headers,  # the Host header still has the name
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.host},  # and so has the certificate check
        )
        return await self._network.handle_async_request(pinned)

    async def aclose(self) -> None:
        """Close the connections."""
        await self._network.aclose()


def pinned_client(*, timeout: float, resolve: Resolve | None = None, **kwargs: Any) -> httpx.AsyncClient:
    """A client that reaches public addresses only, at the address it checked. Redirects are NOT followed."""
    return httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, transport=PinnedPublicTransport(resolve=resolve), **kwargs
    )


async def check_url(url: str) -> str:
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Only http and https links can be opened.")
    if parts.username or parts.password:
        raise FetchError("Links with a user name or password in them are not opened.")
    await public_address(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    return parts.geturl()


@dataclass
class Fetched:
    final_url: str
    status: int
    chain: list[dict[str, Any]] = field(default_factory=list)  # [{url, status}] for every redirect hop
    content_type: str = ""
    text: str = ""
    truncated: bool = False


async def fetch(
    url: str,
    *,
    timeout: float = 10.0,
    max_bytes: int = MAX_BYTES,
    want_body: bool = True,
    client: httpx.AsyncClient | None = None,
) -> Fetched:
    async with get_tracer().span("web_fetch.fetch", host=host_of(url), want_body=want_body) as span:
        out = await _fetch(url, timeout=timeout, max_bytes=max_bytes, want_body=want_body, client=client)
        span.set_attribute("status_code", out.status)
        span.set_attribute("redirect_count", len(out.chain))
        span.set_attribute("content_type", out.content_type)
        span.set_attribute("body_chars", len(out.text))
        span.set_attribute("truncated", out.truncated)
        return out


async def _fetch(
    url: str, *, timeout: float, max_bytes: int, want_body: bool, client: httpx.AsyncClient | None
) -> Fetched:
    own = client is None
    # Our own client connects to the address each hop's check approved (PinnedPublicTransport); an injected one is a test's.
    client = client or pinned_client(timeout=timeout, headers={"User-Agent": USER_AGENT})
    chain: list[dict[str, Any]] = []
    try:
        current = await check_url(url)
        for _ in range(MAX_REDIRECTS + 1):
            try:
                async with client.stream("GET", current, timeout=timeout) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        chain.append({"url": current, "status": resp.status_code})
                        current = await check_url(urljoin(current, resp.headers["location"]))
                        continue
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    body, truncated = b"", False
                    if want_body and (ctype in ("", "text/html", "application/xhtml+xml", "text/plain")):
                        async for chunk in resp.aiter_bytes():
                            body += chunk
                            if len(body) >= max_bytes:
                                body, truncated = body[:max_bytes], True
                                break
                    return Fetched(
                        current,
                        resp.status_code,
                        chain,
                        ctype,
                        body.decode(resp.encoding or "utf-8", "replace"),
                        truncated,
                    )
            except httpx.HTTPError as exc:
                raise FetchError(f"The page could not be reached ({type(exc).__name__}).") from None
        raise FetchError(f"The link redirects more than {MAX_REDIRECTS} times.")
    finally:
        if own:
            await client.aclose()


_META = re.compile(r"<meta\s+[^>]*>", re.I)
_ATTR = re.compile(r'([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
_LINK = re.compile(r"<link\s+[^>]*>", re.I)


def _attrs(tag: str) -> dict[str, str]:
    return {
        m.group(1).lower(): unescape(m.group(2) if m.group(2) is not None else m.group(3)) for m in _ATTR.finditer(tag)
    }


def parse_metadata(html: str, base_url: str) -> dict[str, Any]:
    """Title, description, canonical link, language, author, dates and Open Graph fields. Text only; nothing is executed."""
    head = html[:200_000]
    meta: dict[str, str] = {}
    for tag in _META.findall(head):
        a = _attrs(tag)
        key = (a.get("property") or a.get("name") or "").lower()
        if key and "content" in a:
            meta.setdefault(key, a["content"].strip())
    canonical = next(
        (
            a["href"]
            for a in (_attrs(t) for t in _LINK.findall(head))
            if "canonical" in a.get("rel", "").lower().split() and a.get("href")
        ),
        "",
    )
    title_m = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    lang_m = re.search(r"<html[^>]*\blang\s*=\s*[\"']([^\"']+)", head, re.I)
    out = {
        "title": meta.get("og:title") or (unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else ""),
        "description": meta.get("og:description") or meta.get("description", ""),
        "canonical_url": urljoin(base_url, canonical) if canonical else meta.get("og:url", ""),
        "site_name": meta.get("og:site_name", ""),
        "language": lang_m.group(1) if lang_m else meta.get("og:locale", ""),
        "author": meta.get("author") or meta.get("article:author", ""),
        "published": meta.get("article:published_time") or meta.get("date", ""),
        "image": urljoin(base_url, meta["og:image"]) if meta.get("og:image") else "",
        "type": meta.get("og:type", ""),
    }
    return {k: v[:500] for k, v in out.items() if v}
