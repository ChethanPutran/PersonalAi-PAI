"""Shared by the integration tests: the pretend service, its connector file and a client that reaches it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI

from pai.common.enums.integrations import AuthKind
from pai.integrations import wiring
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.client import ServiceClient
from pai.security.encryption import configure_encryption_key
from pai.server.factory import create_application
from tests.integrations.fake_service import MAX_BYTES, FakeService, build_server, running
from tests.leaks.helpers import isolated_config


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
                "look_up": _rule("Look a word up.", {"word": "The word."}, on_server="look-up"),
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
    async with running(build_server()) as fake:
        yield fake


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


@pytest.fixture
def full_spec(spec: ConnectorSpec) -> ConnectorSpec:
    """The pretend service with a tool of each effect the tests need."""
    about = "This is a tool of a service that exists only in the tests of PAI."
    tools = {
        "note": {
            "effect": "write",
            "daily_limit": 2,
            "description": f"Save a note. {about}",
            "parameters": {"text": "The note."},
        },
        "publish": {"effect": "outward", "description": f"Publish it. {about}", "parameters": {"text": "What."}},
        "send": {
            "effect": "outward",
            "description": f"Send a message. {about}",
            "parameters": {"to": "Who gets it.", "text": "The message.", "word": "What it answers."},
            "literal": ["to"],
            "subject": [{"label": "Answers", "tool": "look_up", "fields": ["word", "pages"]}],
        },
    }
    data = spec.model_dump(mode="json")
    return ConnectorSpec.model_validate({**data, "keywords": "gizmo", "tools": {**data["tools"], **tools}})


@pytest_asyncio.fixture
async def app(
    tmp_path: Path,
    full_spec: ConnectorSpec,
    client: ServiceClient,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[FastAPI]:
    """The whole of PAI, running, with the pretend service as its only connector."""
    folder = tmp_path / "connectors"
    folder.mkdir()
    (folder / "demo.yaml").write_text(yaml.safe_dump(full_spec.model_dump(mode="json")), encoding="utf-8")
    config = isolated_config(tmp_path)
    config.integrations.enabled = True
    config.integrations.directory = str(folder)
    monkeypatch.setattr(wiring, "ServiceClient", lambda **_: client)
    application = create_application(config)
    async with application.router.lifespan_context(application):
        yield application
