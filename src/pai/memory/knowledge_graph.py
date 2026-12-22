"""Optional Neo4j knowledge graph of entities and relationships; every call degrades to a no-op when it is unavailable."""

from __future__ import annotations

import contextlib
import re
import time
from typing import Any

from loguru import logger
from neo4j import AsyncGraphDatabase
from neo4j.exceptions import AuthError, Neo4jError, ServiceUnavailable

from pai.config.models.memory import KnowledgeGraphBackend, KnowledgeGraphConfig
from pai_trace.tracer import get_tracer

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A graph that was down when the backend started (Neo4j still booting) is tried again on the next write, at most this
# often, instead of staying off until a restart. A refused password is not retried: it will not fix itself.
RECONNECT_SECONDS = 30.0


class KnowledgeGraph:
    """Neo4j-backed entity and relationship graph.

    Optional — the system runs fine without it. `_available` reflects
    whether the driver is connected and authenticated.
    """

    def __init__(self, config: KnowledgeGraphConfig) -> None:
        self.uri = config.uri
        self.user = config.username
        self.password = config.password
        self.driver: Any = None  # neo4j AsyncDriver once connected
        self._last_attempt: float | None = None  # monotonic time of the last connect attempt
        self._clock = time.monotonic
        self._available = False
        self._auth_warned = False  # log the auth failure only once

    @staticmethod
    def _validate_identifier(value: str, field: str) -> str:
        if not _IDENTIFIER.fullmatch(value):
            raise ValueError(f"Invalid Neo4j {field}: {value!r}")
        return value

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "knowledge_graph.initialize",
            uri=self.uri,
        ) as span:
            self._last_attempt = self._clock()
            if not self.uri:
                span.set_attribute("available", False)
                logger.warning("KnowledgeGraph enabled but no address: set NEO4J__URL (e.g. bolt://pai-neo4j:7687).")
                return
            try:
                self.driver = AsyncGraphDatabase.driver(
                    self.uri,
                    auth=(self.user, self.password),
                )
                await self.driver.verify_connectivity()

                async with self.driver.session() as session:
                    await session.run(
                        """
                        CREATE CONSTRAINT user_id_unique IF NOT EXISTS
                        FOR (u:User) REQUIRE u.id IS UNIQUE
                        """
                    )
                    await session.run(
                        """
                        CREATE CONSTRAINT device_id_unique IF NOT EXISTS
                        FOR (d:Device) REQUIRE d.id IS UNIQUE
                        """
                    )
                    await session.run(
                        """
                        CREATE CONSTRAINT plugin_id_unique IF NOT EXISTS
                        FOR (p:Plugin) REQUIRE p.id IS UNIQUE
                        """
                    )

                self._available = True
                span.set_attribute("available", True)
                logger.info("KnowledgeGraph initialized")

            except (AuthError, Neo4jError, ServiceUnavailable, OSError) as exc:
                # Cleanup without logging "closed" — the graph never opened.
                await self._close_silently()

                span.set_attribute("available", False)
                span.set_attribute(
                    "unavailable_reason",
                    f"{type(exc).__name__}: {str(exc)[:500]}",
                )

                # Classify the failure to give an actionable message.
                msg = str(exc)
                if isinstance(exc, AuthError) or "unauthorized" in msg.lower():
                    self._log_auth_failure()
                else:
                    logger.warning(
                        "KnowledgeGraph unavailable at {}: {}. Continuing without it (optional feature).",
                        self.uri,
                        exc,
                    )

    def _log_auth_failure(self) -> None:
        """Log the auth failure once, with copy-pasteable remediation."""
        if self._auth_warned:
            return
        self._auth_warned = True
        logger.warning(
            "KnowledgeGraph disabled: Neo4j authentication failed.\n"
            "  uri:  {}\n"
            "  user: {}\n"
            "\n"
            "  Neo4j's initial password (`neo4j`) is one-time-only —\n"
            "  it must be changed on first login, so `neo4j/neo4j`\n"
            "  fails after the first successful connect.\n"
            "\n"
            "  Fix one of:\n"
            "    1. Set the real password in .env:\n"
            "         NEO4J__PASSWORD=<your-password>\n"
            "\n"
            "    2. Reset the password (Docker):\n"
            "         docker exec -it pai-neo4j cypher-shell \\\n"
            "           -u neo4j -p <old-password> \\\n"
            "           \"ALTER USER neo4j SET PASSWORD '<new-password>'\"\n"
            "\n"
            "    3. Disable the knowledge graph if you don't need it:\n"
            "         memory.knowledge_graph.enabled: false (config.yaml)\n"
            "\n"
            "  Knowledge graph is optional — all other memory backends\n"
            "  (short-term, long-term, episodic, vector) work without it.",
            self.uri,
            self.user,
        )

    async def _ensure_available(self) -> bool:
        """Connected, or reconnected now when the last attempt is old enough (Neo4j started after the backend)."""
        if self._available:
            return True
        if self._auth_warned or not self.uri:
            return False
        if self._last_attempt is not None and self._clock() - self._last_attempt < RECONNECT_SECONDS:
            return False
        await self.initialize()
        return self._available

    async def _close_silently(self) -> None:
        """Internal cleanup that never logs. Used when init fails before
        the graph was ever usable, and by `close()` itself."""
        if self.driver:
            with contextlib.suppress(Exception):  # closing a broken driver: nothing left to do
                await self.driver.close()
        self.driver = None
        self._available = False

    async def close(self) -> None:
        """Public shutdown — logs at INFO only if the graph was open."""
        was_available = self._available
        await self._close_silently()
        if was_available:
            logger.info("KnowledgeGraph closed")

    # ------------------------------------------------------------------
    # Reads / writes — unchanged
    # ------------------------------------------------------------------

    async def add_entity(self, entity_type: str, entity_id: str, properties: dict[str, Any] | None = None) -> bool:
        tracer = get_tracer()
        async with tracer.span(
            "knowledge_graph.add_entity",
            entity_type=entity_type,
            entity_id=entity_id,
            available=self._available,
        ) as span:
            if not await self._ensure_available():
                span.set_attribute("skipped", "unavailable")
                return False
            entity_type = self._validate_identifier(entity_type, "entity type")
            query = f"""
            MERGE (e:{entity_type} {{id: $id}})
            SET e += $properties
            """
            try:
                async with self.driver.session() as session:
                    await session.run(query, id=entity_id, properties=properties or {})
                span.set_attribute("success", True)
                return True
            except Neo4jError as exc:
                logger.error("Failed to add entity: {}", exc)
                span.set_error(f"Neo4jError: {exc}")
                return False

    async def add_relationship(
        self,
        subject_type: str,
        subject_id: str,
        relation: str,
        object_type: str,
        object_id: str,
        properties: dict[str, Any] | None = None,
    ) -> bool:
        tracer = get_tracer()
        async with tracer.span(
            "knowledge_graph.add_relationship",
            subject_type=subject_type,
            relation=relation,
            object_type=object_type,
            available=self._available,
        ) as span:
            if not await self._ensure_available():
                span.set_attribute("skipped", "unavailable")
                return False
            subject_type = self._validate_identifier(subject_type, "subject type")
            object_type = self._validate_identifier(object_type, "object type")
            relation = self._validate_identifier(relation, "relationship")
            query = f"""
            MATCH (a:{subject_type} {{id: $subject_id}})
            MATCH (b:{object_type} {{id: $object_id}})
            MERGE (a)-[r:{relation}]->(b)
            SET r += $properties
            """
            try:
                async with self.driver.session() as session:
                    await session.run(query, subject_id=subject_id, object_id=object_id, properties=properties or {})
                span.set_attribute("success", True)
                return True
            except Neo4jError as exc:
                logger.error("Failed to add relationship: {}", exc)
                span.set_error(f"Neo4jError: {exc}")
                return False

    async def query(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        tracer = get_tracer()
        async with tracer.span(
            "knowledge_graph.query",
            cypher_length=len(cypher),
            param_count=len(params or {}),
            available=self._available,
        ) as span:
            if not await self._ensure_available():
                span.set_attribute("skipped", "unavailable")
                return []
            try:
                async with self.driver.session() as session:
                    result = await session.run(cypher, params or {})
                    rows = [record.data() async for record in result]
                span.set_attribute("result_count", len(rows))
                return rows
            except Neo4jError as exc:
                logger.error("Knowledge graph query failed: {}", exc)
                span.set_error(f"Neo4jError: {exc}")
                return []

    async def forget_user(self, user_id: str) -> bool:
        """Delete the user's node and every node tagged with their ``user_id`` (account deletion). ``False`` when the
        graph is unavailable or the call failed (logged); the caller treats that as best effort."""
        if not user_id:
            raise ValueError("user_id is required")
        if not await self._ensure_available():
            return False
        try:
            async with self.driver.session() as session:
                await session.run("MATCH (n) WHERE n.user_id = $user_id DETACH DELETE n", user_id=user_id)
            return True
        except Neo4jError as exc:
            logger.error("Failed to purge knowledge graph for a deleted user: {}", exc)
            return False

    async def get_user_graph(self, user_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        return await self.query(
            """
            MATCH (u:User {id: $user_id})-[r]->(n)
            RETURN type(r) AS relation,
                   labels(n) AS labels,
                   n.id AS entity_id,
                   properties(n) AS properties
            LIMIT $limit
            """,
            {"user_id": user_id, "limit": limit},
        )


def create_knowledge_graph(config: KnowledgeGraphConfig) -> KnowledgeGraph:
    """Factory function to create a KnowledgeGraph instance."""
    if config.backend == KnowledgeGraphBackend.NEO4J:
        return KnowledgeGraph(config)
    raise ValueError(f"Unsupported knowledge graph backend: {config.backend}")
