"""The address of the client that really sent a request, for throttles and logs (ISS-0436).

Behind a reverse proxy or a tunnel (cloudflared, Caddy, nginx) every request reaches the backend from the proxy's own
address, so a throttle keyed on ``request.client.host`` puts every caller in one bucket: one attacker locks everybody
out, and password guessing gets one shared budget instead of one per attacker. The proxy passes the real address in a
header, but a header is only as trustworthy as whoever set it: a client talking to the backend directly can send any
``X-Forwarded-For`` it likes.

So a forwarded header is used ONLY when the direct peer is a configured trusted proxy (``api.trusted_proxies``,
addresses or CIDR ranges). Then ``CF-Connecting-IP`` (Cloudflare) is preferred, else the FIRST address of
``X-Forwarded-For`` (the original client as the first proxy saw it). Anything else, or a header that is not an IP
address, falls back to the direct peer. An empty list (the default) keeps the old behaviour: the peer, always.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

from starlette.requests import HTTPConnection

CF_CONNECTING_IP = "cf-connecting-ip"
X_FORWARDED_FOR = "x-forwarded-for"
UNKNOWN_ADDRESS = "unknown"

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_proxies(entries: Iterable[str]) -> tuple[IPNetwork, ...]:
    """Turn ``["172.25.0.0/16", "10.0.0.5"]`` into networks; a bad entry raises ``ValueError`` naming it."""
    networks: list[IPNetwork] = []
    for raw in entries:
        text = str(raw).strip()
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError as err:
            raise ValueError(f"api.trusted_proxies: {text!r} is not an IP address or CIDR range") from err
    return tuple(networks)


def _ip(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not text:
        return None
    try:
        return ipaddress.ip_address(text.strip())
    except ValueError:
        return None


def resolve_client_address(peer: str | None, headers: dict[str, str], trusted: tuple[IPNetwork, ...]) -> str:
    """The real client address given the direct ``peer``, the (lower-cased) request ``headers`` and the trusted proxies."""
    if not peer:
        return UNKNOWN_ADDRESS
    peer_ip = _ip(peer)
    if not trusted or peer_ip is None or not any(peer_ip in net for net in trusted):
        return peer
    forwarded = _ip(headers.get(CF_CONNECTING_IP))
    if forwarded is None:
        first_hop = (headers.get(X_FORWARDED_FOR) or "").split(",")[0]
        forwarded = _ip(first_hop)
    return str(forwarded) if forwarded is not None else peer


def client_address(conn: HTTPConnection) -> str:
    """The real client address of an HTTP request or WebSocket (see the module docstring)."""
    trusted: tuple[IPNetwork, ...] = getattr(conn.app.state, "trusted_proxies", ())
    peer = conn.client.host if conn.client else None
    headers = {
        CF_CONNECTING_IP: conn.headers.get(CF_CONNECTING_IP, ""),
        X_FORWARDED_FOR: conn.headers.get(X_FORWARDED_FOR, ""),
    }
    return resolve_client_address(peer, headers, trusted)
