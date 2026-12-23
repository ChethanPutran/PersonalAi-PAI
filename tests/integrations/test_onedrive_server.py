"""PAI's own OneDrive server, asked through the ordinary service client; Microsoft is a stand-in."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import docx
import httpx2
import openpyxl
import pytest
import pytest_asyncio
from pypdf import PdfWriter

from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import ServiceCallError, ServiceClient
from pai.integrations.file_text import MAX_CHARS, file_text
from pai.integrations.servers import onedrive
from pai.integrations.servers.local import LocalServers
from pai.integrations.tools import offered_tools
from tests.integrations.fake_microsoft import FakeMicrosoft

CONNECTORS = load_connectors(Path(__file__).parents[2] / "connectors")
STORAGE = "files.1drv.com"
FILE = {
    **{
        "id": "AB!12",
        "name": "plan.md",
        "size": 9,
        "file": {"mimeType": "text/markdown"},
        "webUrl": "https://1drv.ms/x",
    },
    **{"lastModifiedDateTime": "2026-04-30T10:00:00Z", "parentReference": {"path": "/drive/root:/Work/2026"}},
}
FOLDER = {"id": "AB!1", "name": "Work", "folder": {"childCount": 1}, "parentReference": {"path": "/drive/root:"}}


class Microsoft(FakeMicrosoft):
    """With one file in one folder."""

    def __init__(self) -> None:
        super().__init__()
        self.size = 9
        self.fetched: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """The content of files is at another address."""
        if request.url.host == STORAGE:
            self.fetched.append(request)
            return httpx2.Response(200, content=b"Buy milk\n")
        return super().__call__(request)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """What Graph says to one request."""
        path = request.url.path.removeprefix("/v1.0/me/drive")
        if request.method == "DELETE":
            return httpx2.Response(204)
        if request.method == "GET" and path.endswith("/content"):
            return httpx2.Response(302, headers={"Location": f"https://{STORAGE}/secret-address"})
        if path.endswith("/children") or "/search(" in path:
            return httpx2.Response(200, json={"value": [FOLDER, FILE]})
        return httpx2.Response(200, json=FOLDER if path.endswith("AB!1") else {**FILE, "size": self.size})


@pytest.fixture
def microsoft() -> Microsoft:
    return Microsoft()


@pytest_asyncio.fixture
async def client(microsoft: Microsoft) -> AsyncIterator[ServiceClient]:
    network = httpx2.MockTransport(microsoft)
    hosts = onedrive.HOSTS.items()
    apps = {f"https://{host}": onedrive.build_app(account, file_text, network) for account, host in hosts}
    running = LocalServers(apps)
    await running.start()
    yield ServiceClient(max_result_bytes=65536, mounts=running.mounts)
    await running.shutdown()


@pytest.fixture
def spec() -> ConnectorSpec:
    return CONNECTORS["onedrive"]


@pytest.mark.parametrize("connector", ["onedrive", "onedrive_work"])
async def test_the_connector_file_fits_the_server(connector: str, client: ServiceClient) -> None:
    spec = CONNECTORS[connector]
    offered = offered_tools(spec, await client.list_tools(spec, "token"))
    assert set(offered) == set(spec.tools)
    for name, rule in spec.tools.items():
        assert set(offered[name]["properties"]) == set(rule.parameters), name


async def test_finding_files(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    found = await client.call(spec, "search_files", {"query": "Dana's  plan/1", "limit": 500}, "token")
    asked = microsoft.asked[-1].url
    assert asked.raw_path.decode().startswith("/v1.0/me/drive/root/search(q='Dana%27%27s%20plan%2F1')?")
    assert asked.params["$top"] == "100"
    folder, file = found["files"]
    assert (folder["kind"], folder["folder"]) == ("folder", "/")
    assert (file["file_id"], file["kind"], file["folder"]) == ("AB!12", "text/markdown", "/Work/2026")

    await client.call(spec, "list_folder", {}, "token")
    assert microsoft.asked[-1].url.path.endswith("/me/drive/root/children")
    await client.call(spec, "list_folder", {"folder_id": "AB!1"}, "token")
    assert microsoft.asked[-1].url.path.endswith("/me/drive/items/AB!1/children")
    assert (await client.call(spec, "get_file", {"file_id": "AB!12"}, "token"))["name"] == "plan.md"


async def test_the_token_does_not_follow_to_where_the_content_is(
    spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    assert (await client.call(spec, "read_file", {"file_id": "AB!12"}, "token"))["text"] == "Buy milk\n"
    assert microsoft.asked[-1].headers["authorization"] == "Bearer token"
    assert "authorization" not in microsoft.fetched[0].headers


async def test_what_cannot_be_read_is_not_fetched(
    spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    with pytest.raises(ServiceCallError, match="is a folder"):
        await client.call(spec, "read_file", {"file_id": "AB!1"}, "token")
    microsoft.size = onedrive.MAX_READ_BYTES + 1
    with pytest.raises(ServiceCallError, match="too large"):
        await client.call(spec, "read_file", {"file_id": "AB!12"}, "token")
    assert not microsoft.fetched


async def test_a_new_file_never_replaces_one(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    await client.call(spec, "create_file", {"name": "Füße 1", "text": "Grüezi"}, "token")
    sent = microsoft.asked[-1]
    assert sent.method == "PUT" and unquote(sent.url.path).endswith("/me/drive/root:/Füße 1.txt:/content")
    assert sent.url.params["@microsoft.graph.conflictBehavior"] == "fail"
    assert (sent.headers["content-type"], sent.content.decode()) == ("text/plain", "Grüezi")

    microsoft.refuse = 409
    with pytest.raises(ServiceCallError, match="same name"):
        await client.call(spec, "create_file", {"name": "plan.md", "text": "x"}, "token")


async def test_sharing_and_the_recycle_bin(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    shared = {"file_id": "AB!12", "person": "dana@example.com"}
    await client.call(spec, "share_file", shared, "token")
    assert microsoft.asked[-1].url.path.endswith("/items/AB!12/invite")
    assert microsoft.sent == {
        **{"recipients": [{"email": "dana@example.com"}], "roles": ["read"]},
        **{"requireSignIn": True, "sendInvitation": True},
    }
    await client.call(spec, "share_file", {**shared, "role": "writer"}, "token")
    assert microsoft.sent["roles"] == ["write"]
    assert await client.call(spec, "trash_file", {"file_id": "AB!12"}, "token") == {"moved_to_recycle_bin": True}
    assert microsoft.asked[-1].method == "DELETE"


@pytest.mark.parametrize(
    ("tool", "arguments", "text"),
    [
        ("get_file", {"file_id": ".."}, "not an id"),
        ("search_files", {"query": " "}, "what to look for"),
        ("create_file", {"name": "../x.txt", "text": "a"}, "name of a file"),
        ("create_file", {"name": "report.docx", "text": "a"}, "Only text files"),
        ("share_file", {"file_id": "AB!12", "person": "Dana"}, "not a mail address"),
        ("share_file", {"file_id": "AB!12", "person": "dana@example.com", "role": "owner"}, "role"),
    ],
)
async def test_what_makes_no_sense_never_reaches_microsoft(
    tool: str, arguments: dict[str, Any], text: str, spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    with pytest.raises(ServiceCallError, match=text):
        await client.call(spec, tool, arguments, "token")
    assert not microsoft.asked


def _word() -> bytes:
    document, out = docx.Document(), io.BytesIO()
    document.add_paragraph("Hello Word")
    document.save(out)
    return out.getvalue()


def _excel() -> bytes:
    book, out = openpyxl.Workbook(), io.BytesIO()
    book.active.append(["Item", "Price"])
    book.active.append(["Milk", 2])
    book.save(out)
    return out.getvalue()


def _empty_pdf() -> bytes:
    writer, out = PdfWriter(), io.BytesIO()
    writer.add_blank_page(72, 72)
    writer.write(out)
    return out.getvalue()


def test_the_text_of_office_files() -> None:
    assert "Hello Word" in file_text("a.docx", _word())
    assert "Milk" in file_text("A.XLSX", _excel())
    assert file_text("LICENSE", b"free") == "free"
    assert file_text("a.txt", b"x" * (MAX_CHARS + 5)).endswith("[shortened: the file goes on]")


@pytest.mark.parametrize(
    ("name", "content", "text"),
    [
        ("scan.pdf", _empty_pdf(), "no text"),
        ("a.docx", b"no zip", "damaged"),
        ("a.pptx", b"PK\x03\x04\x00\x00", "not text"),
        ("empty.txt", b"", "no text"),
    ],
)
def test_a_file_without_text_says_so(name: str, content: bytes, text: str) -> None:
    with pytest.raises(ValueError, match=text):
        file_text(name, content)
