"""Fetch a web page FROM THE SERVER for ``web.get_page_metadata`` / ``web.resolve_url``.

The URL is chosen by the user or the model, so this is an SSRF surface. Rules: http(s) only, no credentials in the URL,
every hop (the first URL and each redirect) must resolve ONLY to public addresses (loopback, private, link-local, metadata,
multicast and reserved ranges are refused), at most MAX_REDIRECTS hops, a hard byte cap and a timeout. Redirects are followed
by hand so each hop is checked. Known limit: DNS is resolved by the check and again by the HTTP client, so a hostile DNS
server could still answer differently the second time; keep the backend's egress firewall as the second layer.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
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


async def check_url(url: str) -> str:
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Only http and https links can be opened.")
    if parts.username or parts.password:
        raise FetchError("Links with a user name or password in them are not opened.")
    host = parts.hostname
    try:
        literal = ipaddress.ip_address(host)
        addrs = [str(literal)]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM
            )
        except OSError:
            raise FetchError(f"The address '{host}' could not be found.") from None
        addrs = sorted({i[4][0] for i in infos})
    if not addrs or not all(is_public_address(a) for a in addrs):
        raise FetchError("That link points to a private or internal address, so it is not opened.")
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
    client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT})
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
