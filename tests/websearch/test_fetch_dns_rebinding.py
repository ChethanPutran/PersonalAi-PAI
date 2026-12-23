"""ISS-0432: the link reader and the generated-file download connect to the address they checked (no DNS rebinding).

A hostile DNS server can answer "public" when the name is checked and "private" when the HTTP client resolves it again.
``PinnedPublicTransport`` resolves once per request and sends the request to that very IP, keeping the Host header and the
TLS server name. No test here touches the network: the resolver is a fake and the network an ``httpx.MockTransport``.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from pai.websearch import fetch as f

PUBLIC = "93.184.216.34"
PRIVATE = "10.24.36.121"


def _rebinding(*answers: str) -> Callable[[str, int], object]:
    """A resolver that gives ``answers`` in turn (the last one again once they run out), counting its calls."""
    calls: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        calls.append(host)
        return [answers[min(len(calls), len(answers)) - 1]]

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


def _network(seen: list[httpx.Request], handler: Callable[[httpx.Request], httpx.Response] | None = None):
    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return (
            handler(request)
            if handler
            else httpx.Response(200, text="<title>ok</title>", headers={"content-type": "text/html"})
        )

    return httpx.MockTransport(record)


@pytest.mark.asyncio
async def test_a_name_that_rebinds_to_a_private_address_is_never_connected_to(monkeypatch) -> None:
    resolve = _rebinding(PUBLIC, PRIVATE)  # the check sees a public address, the connection would see a private one
    monkeypatch.setattr(f, "resolve_host", resolve)
    seen: list[httpx.Request] = []
    client = httpx.AsyncClient(transport=f.PinnedPublicTransport(network=_network(seen)), follow_redirects=False)

    with pytest.raises(f.FetchError, match="could not be reached"):
        await f.fetch("http://rebind.example/", client=client)
    assert seen == []  # nothing left the server
    assert len(resolve.calls) == 2  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_the_request_goes_to_the_checked_ip_with_the_name_in_host_and_sni(monkeypatch) -> None:
    monkeypatch.setattr(f, "resolve_host", _rebinding(PUBLIC))
    seen: list[httpx.Request] = []
    client = httpx.AsyncClient(transport=f.PinnedPublicTransport(network=_network(seen)), follow_redirects=False)

    got = await f.fetch("https://site.example:8443/page", client=client)
    (sent,) = seen
    assert (sent.url.host, sent.url.port, sent.url.path) == (PUBLIC, 8443, "/page")
    assert sent.headers["host"] == "site.example:8443"
    assert sent.extensions["sni_hostname"] == "site.example"
    assert got.final_url == "https://site.example:8443/page"  # the user sees the name, not the IP


@pytest.mark.asyncio
async def test_a_redirect_to_a_name_that_rebinds_is_refused_at_the_hop(monkeypatch) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        return [PRIVATE] if host == "inside.example" else [PUBLIC]

    monkeypatch.setattr(f, "resolve_host", resolve)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://inside.example/admin"})

    client = httpx.AsyncClient(
        transport=f.PinnedPublicTransport(network=_network(seen, handler)), follow_redirects=False
    )
    with pytest.raises(f.FetchError, match="private"):
        await f.fetch("http://out.example/", client=client)
    assert [r.headers["host"] for r in seen] == ["out.example"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [PRIVATE, "127.0.0.1", "169.254.169.254", "::1"])
async def test_the_transport_alone_refuses_private_answers(answer: str) -> None:
    seen: list[httpx.Request] = []
    transport = f.PinnedPublicTransport(network=_network(seen), resolve=_rebinding(answer))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("http://a.example/")
    assert seen == []


@pytest.mark.asyncio
async def test_an_ipv6_answer_is_bracketed_in_the_pinned_url() -> None:
    seen: list[httpx.Request] = []
    transport = f.PinnedPublicTransport(network=_network(seen), resolve=_rebinding("2606:4700:4700::1111"))
    async with httpx.AsyncClient(transport=transport) as client:
        await client.get("https://v6.example/x")
    (sent,) = seen
    assert sent.url.host == "2606:4700:4700::1111" and sent.headers["host"] == "v6.example"


@pytest.mark.asyncio
async def test_the_readers_own_client_is_the_pinned_one(monkeypatch) -> None:
    """Without an injected client, ``fetch`` builds its client with ``pinned_client`` (so production is pinned)."""
    monkeypatch.setattr(f, "resolve_host", _rebinding(PUBLIC, PRIVATE))
    seen: list[httpx.Request] = []
    built: list[httpx.AsyncClient] = []

    def fake_pinned_client(**kwargs: object) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=f.PinnedPublicTransport(network=_network(seen)), follow_redirects=False)
        built.append(client)
        return client

    monkeypatch.setattr(f, "pinned_client", fake_pinned_client)
    with pytest.raises(f.FetchError):
        await f.fetch("http://rebind.example/")
    assert len(built) == 1 and seen == []


def test_pinned_client_uses_the_pinned_transport_and_follows_no_redirects() -> None:
    client = f.pinned_client(timeout=1.0)
    assert isinstance(client._transport, f.PinnedPublicTransport)
    assert client.follow_redirects is False


@pytest.mark.asyncio
async def test_a_generated_file_link_that_rebinds_is_not_downloaded(monkeypatch) -> None:
    from pai.config.models.generation import GenerationConfig
    from pai.generation import service as gen
    from pai.generation.service import GenerationError, GenerationService

    monkeypatch.setattr(f, "resolve_host", _rebinding(PUBLIC, PRIVATE))
    seen: list[httpx.Request] = []

    def fake_pinned_client(**kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=f.PinnedPublicTransport(network=_network(seen)), follow_redirects=False)

    monkeypatch.setattr(gen, "pinned_client", fake_pinned_client)
    provider = GenerationService(GenerationConfig(), type("S", (), {"generation_api_key": "sk"})())
    with pytest.raises(GenerationError, match="could not be downloaded"):
        await provider._download("https://cdn.example/image.png")
    assert seen == []
