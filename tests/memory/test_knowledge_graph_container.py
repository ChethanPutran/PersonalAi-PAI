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


async def test_forgetting_a_session_deletes_what_only_it_named(graph: KnowledgeGraph) -> None:
    """PAI-MEM-012: shared nodes and edges stay, someone else's are untouched, the user's own node stays."""
    for user in ("u1", "u2"):
        await graph.add_entity("User", user, {"user_id": user})
    for user, node, relation, session in (
        ("u1", "both", "KNOWS", "s1"),
        ("u1", "both", "KNOWS", "s2"),
        ("u1", "both", "WORKS_WITH", "s1"),
        ("u1", "only", "KNOWS", "s1"),
        ("u2", "theirs", "KNOWS", "s1"),
    ):
        await graph.add_entity("Person", node, {"user_id": user, "name": node}, session_id=session)
        await graph.add_relationship("User", user, relation, "Person", node, session_id=session)

    assert await graph.forget_session("u1", "s1") is True

    rows = await graph.get_user_graph("u1")
    assert [(r["entity_id"], r["relation"]) for r in rows] == [("both", "KNOWS")]
    assert rows[0]["properties"]["sessions"] == ["s2"]
    assert await graph.query("MATCH (n {id: 'only'}) RETURN n.id AS id") == []
    assert [r["entity_id"] for r in await graph.get_user_graph("u2")] == ["theirs"]
    assert await graph.forget_session("u1", "s2") is True
    assert await graph.query("MATCH (n) WHERE n.user_id = 'u1' RETURN n.id AS id") == [{"id": "u1"}]


async def test_a_node_older_than_sessions_is_never_deleted_by_a_later_chat(graph: KnowledgeGraph) -> None:
    await graph.add_entity("User", "u1", {"user_id": "u1"})
    await graph.add_entity("Person", "old", {"user_id": "u1", "name": "Ravi", "updated_at": "2026-12-01T00:00:00+00:00"})
    assert [n["name"] for n in await graph.nodes_without_session("u1")] == ["Ravi"]
    await graph.add_entity("Person", "old", {"key": "k", "value": "v"}, session_id="s1")
    assert await graph.nodes_without_session("u1") == []
    await graph.forget_session("u1", "s1")
    assert await graph.fact_nodes("u1") == [{"id": "old", "value": "v"}]
    assert await graph.delete_nodes("u1", ["old", "u1"]) is True
    assert await graph.query("MATCH (n) RETURN n.id AS id") == [{"id": "u1"}]
