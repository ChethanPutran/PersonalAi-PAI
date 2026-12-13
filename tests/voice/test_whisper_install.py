import httpx
import pytest

from pai.voice.whisper_install import ensure_whisper_model


def _client(installed, calls):
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": m} for m in installed]})
        return httpx.Response(201, json={})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_present_model_is_not_reinstalled():
    calls = []
    assert await ensure_whisper_model("http://w/v1", "a/b", client=_client(["a/b"], calls)) == "present"
    assert calls == [("GET", "/v1/models")]


@pytest.mark.asyncio
async def test_missing_model_is_installed():
    calls = []
    assert await ensure_whisper_model("http://w/v1", "a/b", client=_client([], calls)) == "installed"
    assert calls[-1] == ("POST", "/v1/models/a/b")


@pytest.mark.asyncio
async def test_unreachable_server_reports_failure():
    def boom(req):
        raise httpx.ConnectError("down")

    c = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    assert (await ensure_whisper_model("http://w/v1", "a/b", client=c)).startswith("failed")
