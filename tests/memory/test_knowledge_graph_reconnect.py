"""A knowledge graph that was down when the backend started connects on a later write (Neo4j booting after the backend)."""

from __future__ import annotations

from typing import Any

from pai.config.models.memory import KnowledgeGraphConfig
from pai.memory import knowledge_graph as kg_mod
from pai.memory.knowledge_graph import RECONNECT_SECONDS, KnowledgeGraph


class _Session:
    def __init__(self, runs: list[str]) -> None:
        self.runs = runs

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def run(self, query: str, **params: Any) -> None:
        self.runs.append(query)


class _Driver:
    def __init__(self, up: bool) -> None:
        self.up, self.runs = up, []

    async def verify_connectivity(self) -> None:
        if not self.up:
            raise kg_mod.ServiceUnavailable("connection refused")

    def session(self) -> _Session:
        return _Session(self.runs)

    async def close(self) -> None: ...


def _graph(
    monkeypatch: Any, server: dict[str, bool], uri: str | None = "bolt://pai-neo4j:7687"
) -> tuple[KnowledgeGraph, list[float]]:
    drivers: list[_Driver] = []

    def make_driver(uri: str, auth: Any) -> _Driver:
        drivers.append(_Driver(server["up"]))
        return drivers[-1]

    monkeypatch.setattr(kg_mod.AsyncGraphDatabase, "driver", make_driver)
    graph = KnowledgeGraph(KnowledgeGraphConfig(uri=uri, username="neo4j", password="x" * 12))
    now = [1000.0]
    graph._clock = lambda: now[0]
    return graph, now


async def test_a_graph_down_at_start_connects_on_a_later_write(monkeypatch: Any) -> None:
    server = {"up": False}
    graph, now = _graph(monkeypatch, server)
    await graph.initialize()
    assert graph._available is False

    server["up"] = True
    assert await graph.add_entity("User", "u1") is False  # too soon after the failed attempt: no reconnect storm
    now[0] += RECONNECT_SECONDS
    assert await graph.add_entity("User", "u1") is True
    assert graph._available is True


async def test_no_address_means_no_attempt_and_no_retry(monkeypatch: Any) -> None:
    graph, now = _graph(monkeypatch, {"up": True}, uri=None)
    await graph.initialize()
    now[0] += RECONNECT_SECONDS * 2
    assert await graph.add_entity("User", "u1") is False
    assert await graph.query("RETURN 1") == []


async def test_a_refused_password_is_not_retried(monkeypatch: Any) -> None:
    graph, now = _graph(monkeypatch, {"up": True})
    graph._auth_warned = True  # what _log_auth_failure leaves behind
    now[0] += RECONNECT_SECONDS * 2
    assert await graph.add_relationship("User", "u1", "KNOWS", "Person", "p") is False
