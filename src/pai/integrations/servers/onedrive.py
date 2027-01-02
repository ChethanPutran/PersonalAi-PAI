"""An MCP server for OneDrive over Microsoft Graph: the files in the user's own drive.

Facts of the API used here (its reference, read 2026-12-23): storing a file replaces one with the same name unless told
to fail; deleting moves a file to the recycle bin; a file's content comes from another address that needs no token.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import quote

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette

from pai.integrations.servers.graph import GraphApi, MicrosoftSignIn, account, address, count, part, path_id
from pai.integrations.servers.signed_in import as_app, signed_in_server

#: Gives the text of a file from its name and content; ``ValueError`` says in plain words why there is none.
ReadText = Callable[[str, bytes], str]

HOSTS = {MicrosoftSignIn.PERSONAL: "onedrive.pai.invalid", MicrosoftSignIn.WORK: "onedrive-work.pai.invalid"}
MAX_FILES = 100
MAX_READ_BYTES = 20 * 1024 * 1024
#: What a new file may be: a text called .docx would be a broken Word file.
TEXT_TYPES = {"txt": "text/plain", "md": "text/markdown", "csv": "text/csv", "json": "application/json"}
_FIELDS = "id,name,size,file,folder,lastModifiedDateTime,webUrl,parentReference"
_ROLES = {"reader": "read", "writer": "write"}


def _file(item: dict[str, Any]) -> dict[str, Any]:
    folder = part(item, "parentReference").get("path")  # /drive/root:/Reports/2026
    return {
        "file_id": item.get("id"),
        "name": item.get("name"),
        "kind": "folder" if "folder" in item else part(item, "file").get("mimeType") or "file",
        "size": item.get("size"),
        "changed": item.get("lastModifiedDateTime"),
        "folder": folder.partition("root:")[2] or "/" if isinstance(folder, str) else None,
        "url": item.get("webUrl"),
    }


def _new_name(name: str) -> tuple[str, str]:
    """The name of a new file and what it is; without an ending it becomes a text file."""
    clean = name.strip()
    if not clean or clean.startswith(".") or any(sign in clean for sign in '"*:<>?/\\|'):
        raise ToolError("That cannot be the name of a file in OneDrive.")
    base, dot, ending = clean.rpartition(".")
    if not dot:
        return f"{clean}.txt", TEXT_TYPES["txt"]
    kind = TEXT_TYPES.get(ending.lower())
    if kind is None:
        raise ToolError(f"Only text files can be made here: {', '.join(TEXT_TYPES)}.")
    return f"{base}.{ending}", kind


def _add_tools(server: MCPServer, api: GraphApi, read_text: ReadText) -> None:
    @server.tool()
    async def get_account() -> dict[str, Any]:
        return await account(api)

    @server.tool()
    async def search_files(query: str, limit: int = 20) -> dict[str, Any]:
        words = " ".join(query.split())
        if not words:
            raise ToolError("Say what to look for, or use list_folder.")
        path = f"/me/drive/root/search(q='{quote(words.replace(chr(39), chr(39) * 2), safe='')}')"
        found = await api.page(path, select=_FIELDS, top=count(limit, MAX_FILES))
        return {"truncated": found.has_more, "files": [_file(item) for item in found.items]}

    @server.tool()
    async def list_folder(folder_id: str = "", limit: int = 50) -> dict[str, Any]:
        folder = f"items/{path_id(folder_id)}" if folder_id else "root"
        found = await api.page(f"/me/drive/{folder}/children", select=_FIELDS, top=count(limit, MAX_FILES))
        return {"truncated": found.has_more, "files": [_file(item) for item in found.items]}

    @server.tool()
    async def get_file(file_id: str) -> dict[str, Any]:
        return _file(await api.get(f"/me/drive/items/{path_id(file_id)}", select=_FIELDS))

    @server.tool()
    async def read_file(file_id: str) -> dict[str, Any]:
        path = f"/me/drive/items/{path_id(file_id)}"
        file = _file(await api.get(path, select=_FIELDS))
        if file["kind"] == "folder":
            raise ToolError("That is a folder. Use list_folder to see what is in it.")
        if (file["size"] or 0) > MAX_READ_BYTES:
            raise ToolError(f"This file is too large to read here (more than {MAX_READ_BYTES // 1024 // 1024} MB).")
        content = await api.download(f"{path}/content")
        try:
            text = await asyncio.to_thread(read_text, str(file["name"]), content)
        except ValueError as err:
            raise ToolError(str(err)) from err
        return {"name": file["name"], "changed": file["changed"], "text": text}

    @server.tool()
    async def create_file(name: str, text: str) -> dict[str, Any]:
        full_name, kind = _new_name(name)
        path = f"/me/drive/root:/{quote(full_name, safe='')}:/content"
        keep = {"@microsoft.graph.conflictBehavior": "fail"}  # or it would replace a file of the user
        return _file(await api.upload(path, text.encode(), kind, **keep))

    @server.tool()
    async def share_file(file_id: str, person: str, role: Literal["reader", "writer"] = "reader") -> dict[str, Any]:
        invitation = {"recipients": [{"email": address(person)}], "roles": [_ROLES[role]]}
        how = {"requireSignIn": True, "sendInvitation": True}  # only this person, and they are told
        await api.post(f"/me/drive/items/{path_id(file_id)}/invite", {**invitation, **how})
        return {"shared_with": person, "role": role}

    @server.tool()
    async def trash_file(file_id: str) -> dict[str, Any]:
        await api.delete(f"/me/drive/items/{path_id(file_id)}")
        return {"moved_to_recycle_bin": True}


def build_app(
    sign_in: MicrosoftSignIn, read_text: ReadText, transport: httpx2.AsyncBaseTransport | None = None
) -> Starlette:
    """The server for one kind of account. PAI's words for its tools are in ``connectors/onedrive.yaml``."""
    server = signed_in_server("onedrive", HOSTS[sign_in], sign_in)
    _add_tools(server, GraphApi(transport), read_text)
    return as_app(server, HOSTS[sign_in])
