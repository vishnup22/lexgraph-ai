"""Live-service fixtures. These tests talk to real PostgreSQL / Neo4j / Qdrant containers.

Start them with ``docker compose up -d --wait``. When a service is unreachable the tests are
SKIPPED with the reason shown; set ``LEXGRAPH_REQUIRE_INTEGRATION=1`` (as CI does) to turn
that into a failure so a skipped live test is never mistaken for a passing one.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
from neo4j.exceptions import ServiceUnavailable
from psycopg import sql

from lexgraph.ontology.store import Neo4jGraphStore
from lexgraph.persistence.database import Database
from lexgraph.persistence.migrations import apply_migrations

ADMIN_DSN = os.environ.get(
    "LEXGRAPH_TEST_DATABASE_URL",
    "postgresql://lexgraph:lexgraph-dev-only@127.0.0.1:55432/lexgraph",
)
REQUIRE = os.environ.get("LEXGRAPH_REQUIRE_INTEGRATION") == "1"


def unavailable(service: str, error: Exception) -> None:
    message = f"{service} unavailable ({type(error).__name__}: {error})"
    if REQUIRE:
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture
def anyio_backend() -> tuple[str, dict[str, Any]]:
    # psycopg's async mode requires a selector event loop on Windows.
    return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}


def _dsn_for(database_name: str) -> str:
    base, _, _ = ADMIN_DSN.rpartition("/")
    return f"{base}/{database_name}"


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    name = f"lexgraph_test_{uuid.uuid4().hex[:12]}"
    try:
        admin = await psycopg.AsyncConnection.connect(ADMIN_DSN, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as error:
        unavailable("PostgreSQL", error)
    async with admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    db = Database(_dsn_for(name), max_size=4)
    await db.open()
    try:
        await apply_migrations(db)
        yield db
    finally:
        await db.close()
        async with await psycopg.AsyncConnection.connect(ADMIN_DSN, autocommit=True) as admin:
            await admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


async def delete_test_nodes(store: Neo4jGraphStore) -> None:
    """Remove only test-namespaced nodes: synthetic documents/paragraphs and "test-" nodes.

    Neo4j Community has a single database, which a developer's local stack may share. Shared
    authority nodes are MERGEd and left in place. (Regression: a whole-database wipe here
    destroyed non-test data.)
    """
    await store._driver.execute_query(
        "MATCH (n) WHERE n.key STARTS WITH 'synthetic:' OR n.key STARTS WITH 'test-'"
        " DETACH DELETE n"
    )


@pytest.fixture
async def graph() -> AsyncIterator[Neo4jGraphStore]:
    store = Neo4jGraphStore.connect(
        os.environ.get("LEXGRAPH_TEST_NEO4J_URI", "bolt://127.0.0.1:7687"),
        "neo4j",
        os.environ.get("LEXGRAPH_TEST_NEO4J_PASSWORD", "lexgraph-dev-only"),
    )
    try:
        await store.ping()
    except (ServiceUnavailable, OSError) as error:
        await store.close()
        unavailable("Neo4j", error)
    await store.ensure_schema()
    yield store
    await delete_test_nodes(store)
    await store.close()
