"""Shared by the integration tests: the pretend service, its connector file and a client that reaches it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.integrations import AuthKind
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.client import ServiceClient
from pai.security.encryption import configure_encryption_key
from tests.integrations.fake_service import MAX_BYTES, FakeService, build_server


def _rule(about: str, parameters: dict[str, str] | None = None, **more: Any) -> dict[str, Any]:
    description = f"{about} This is a tool of a service that exists only in the tests of PAI."
    return {"effect": "read", "description": description, "parameters": parameters or {}, **more}


@pytest.fixture
def spec() -> ConnectorSpec:
    """The connector file of the pretend service."""
    return ConnectorSpec.model_validate(
        {
            "id": "demo",
            "name": "Demo",
            "description": "A service that exists only in this test.",
            "auth": AuthKind.TOKEN,
            "token_help": "Make one.",
            "account": {"tool": "whoami", "field": "login"},
            "url": "https://demo.example/mcp",
            "tools": {
                "whoami": _rule("Who it is."),
                "search": _rule(
                    "Find things.", {"query": "Words to look for.", "colour": "The server has no such one."}
                ),
                "page": _rule("Read a page.", {"size": "How long."}),
                "fail": _rule("Fails.", {"why": "The reason."}),
                "slow": _rule("Takes long.", timeout_seconds=1),
                "needs_more": _rule("Half described.", {"a": "The first half."}),
                "gone": _rule("The server dropped it."),
            },
        }
    )


@pytest_asyncio.fixture
async def service() -> AsyncIterator[FakeService]:
    """The pretend service, running."""
    app = build_server().streamable_http_app(host="demo.example")
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:  # one task opens and closes it, as its task group demands
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    await started.wait()
    yield FakeService(app)
    stop.set()
    await task


@pytest.fixture
def client(service: FakeService) -> ServiceClient:
    """A client whose network is the pretend service."""
    return ServiceClient(max_result_bytes=MAX_BYTES, transport=service)


@pytest.fixture(autouse=True)
def encryption_key() -> Iterator[None]:
    """A key for the stored tokens."""
    configure_encryption_key("test-key")
    yield
    configure_encryption_key(None)
