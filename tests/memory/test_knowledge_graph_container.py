"""`KnowledgeGraph` against a REAL Neo4j (the graph backend), started in a throwaway Docker container.

The class had no direct test: a Cypher typo or a changed driver would only show in production, where the graph is
optional and failures are swallowed. Skipped when Docker is not usable; the container is always removed. The image
version matches the README of the project (Neo4j 5.22).
"""

from __future__ import annotations

import shutil
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest

from pai.config.models.memory import KnowledgeGraphConfig
from pai.memory.knowledge_graph import KnowledgeGraph

IMAGE = "neo4j:5.22"
PASSWORD = "pai-test-only-pw"  # a throwaway container on a random localhost port
STARTUP_SECONDS = 120


def _docker(*args: str, timeout: float = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


def _docker_usable() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return _docker("info", timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not _docker_usable(), reason="Docker is not available")


@pytest.fixture(scope="module")
def bolt_uri() -> Iterator[str]:
    """Start Neo4j, wait until a query works, yield its bolt URI, always remove the container."""
    name = f"pai-test-neo4j-{uuid.uuid4().hex[:8]}"
    started = _docker(
        "run", "-d", "--rm", "--name", name, "-e", f"NEO4J_AUTH=neo4j/{PASSWORD}", "-p", "127.0.0.1::7687", IMAGE
    )
    if started.returncode != 0:
        pytest.skip(f"could not start {IMAGE}: {started.stderr.strip()[:200]}")
    try:
        deadline = time.monotonic() + STARTUP_SECONDS
        while _docker("exec", name, "cypher-shell", "-u", "neo4j", "-p", PASSWORD, "RETURN 1").returncode != 0:
            if time.monotonic() > deadline:
                pytest.fail(f"Neo4j did not become ready in {STARTUP_SECONDS} s")
            time.sleep(2)
        port = _docker("port", name, "7687/tcp").stdout.strip().splitlines()[0].rsplit(":", 1)[-1]
        yield f"bolt://127.0.0.1:{port}"
    finally:
        _docker("rm", "-f", "-v", name)  # -v: its data too, half a GB each time


@pytest.fixture
async def graph(bolt_uri: str) -> AsyncIterator[KnowledgeGraph]:
    kg = KnowledgeGraph(KnowledgeGraphConfig(uri=bolt_uri, username="neo4j", password=PASSWORD))
    await kg.initialize()
    assert kg._available, "the graph should connect to the container"
    await kg.query("MATCH (n) DETACH DELETE n")  # every test starts empty
    try:
        yield kg
    finally:
        await kg.close()


async def test_entities_and_relationships_are_stored_and_adding_twice_does_not_duplicate(graph: KnowledgeGraph) -> None:
    assert await graph.add_entity("User", "u1", {"name": "Ada"})
    assert await graph.add_entity("Device", "d1", {"kind": "laptop"})
    assert await graph.add_relationship("User", "u1", "OWNS", "Device", "d1", {"since": 2026})
    assert await graph.add_relationship("User", "u1", "OWNS", "Device", "d1")  # MERGE: no second edge

    rows = await graph.get_user_graph("u1")
    assert len(rows) == 1
    assert rows[0]["relation"] == "OWNS" and rows[0]["labels"] == ["Device"] and rows[0]["entity_id"] == "d1"
    assert rows[0]["properties"] == {"id": "d1", "kind": "laptop"}


async def test_one_users_graph_never_contains_another_users_entities(graph: KnowledgeGraph) -> None:
    for user, device in (("u1", "d1"), ("u2", "d2")):
        await graph.add_entity("User", user)
        await graph.add_entity("Device", device)
        await graph.add_relationship("User", user, "OWNS", "Device", device)

    assert [r["entity_id"] for r in await graph.get_user_graph("u1")] == ["d1"]
    assert [r["entity_id"] for r in await graph.get_user_graph("u2")] == ["d2"]
    assert await graph.get_user_graph("nobody") == []


async def test_a_label_or_relation_that_is_not_a_plain_identifier_is_refused_before_any_query(
    graph: KnowledgeGraph,
) -> None:
    await graph.add_entity("User", "u1")
    with pytest.raises(ValueError, match="Invalid Neo4j"):
        await graph.add_entity("User) DETACH DELETE (x", "boom")
    with pytest.raises(ValueError, match="Invalid Neo4j"):
        await graph.add_relationship("User", "u1", "OWNS]->(x) DETACH DELETE (y", "Device", "d1")
    assert await graph.query("MATCH (u:User {id: 'u1'}) RETURN u.id AS id") == [{"id": "u1"}]  # nothing was deleted


async def test_the_unique_id_constraint_exists_and_a_failed_write_is_reported_not_raised(graph: KnowledgeGraph) -> None:
    await graph.add_entity("User", "u1")
    assert await graph.query("CREATE (:User {id: 'u1'})") == []  # violates the constraint: swallowed, logged
    assert await graph.query("MATCH (u:User {id: 'u1'}) RETURN count(u) AS n") == [{"n": 1}]


async def test_a_wrong_password_leaves_the_graph_unavailable_and_every_call_harmless(bolt_uri: str) -> None:
    kg = KnowledgeGraph(KnowledgeGraphConfig(uri=bolt_uri, username="neo4j", password="not-the-password"))
    await kg.initialize()  # does not raise: the graph is optional
    try:
        assert kg._available is False
        assert await kg.add_entity("User", "u1") is False
        assert await kg.get_user_graph("u1") == []
    finally:
        await kg.close()
