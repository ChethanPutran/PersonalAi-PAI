"""Record the tools a service really offers, to write its connector file (``connectors/<id>.yaml``, PAI-PLG-019).

    uv run python scripts/record_connector_tools.py https://mcp.canva.com/mcp canva-tools.json

It opens the browser on this machine to sign in, asks for the list of tools and nothing else, and saves names, texts and
parameters. The sign-in is kept in memory only and given back to the service at the end.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx2
from mcp.client.client import Client
from mcp.client.oauth import BrowserAuth
from mcp.client.streamable_http import streamable_http_client

MAX_PAGES = 20
TIMEOUT_SECONDS = 60


async def record(url: str) -> list[dict[str, object]]:
    """Name, description and input schema of every tool of the server at ``url``."""
    auth = BrowserAuth("PAI").for_server(url)
    await auth.authorize()
    tools: list[dict[str, object]] = []
    try:
        async with (
            httpx2.AsyncClient(auth=auth, timeout=TIMEOUT_SECONDS) as http,
            Client(streamable_http_client(url, http_client=http)) as client,
        ):
            cursor: str | None = None
            for _ in range(MAX_PAGES):
                page = await client.list_tools(cursor=cursor)
                tools += [
                    {"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in page.tools
                ]
                cursor = page.next_cursor
                if not cursor:
                    break
    finally:
        await auth.delete_tokens()
    return tools


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description="Record the tools of an MCP service after signing in to it.")
    parser.add_argument("url", help="address of the MCP server, e.g. https://mcp.canva.com/mcp")
    parser.add_argument("output", type=Path, help="file to write")
    args = parser.parse_args()
    tools = asyncio.run(record(args.url))
    args.output.write_text(json.dumps(tools, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(tools)} tools written to {args.output}")


if __name__ == "__main__":
    main()
