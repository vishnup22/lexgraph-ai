"""Live-database fixture for API tests (skips with a reason when PostgreSQL is down)."""

import asyncio
import os
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql

from lexgraph.persistence.database import Database
from lexgraph.persistence.migrations import apply_migrations

ADMIN_DSN = os.environ.get(
    "LEXGRAPH_TEST_DATABASE_URL", "postgresql://lexgraph:lexgraph-dev-only@127.0.0.1:55432/lexgraph"
)


def _run(coro: Any) -> Any:
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


@pytest.fixture
def database_url() -> Iterator[str]:
    name = f"lexgraph_api_{uuid.uuid4().hex[:12]}"
    try:
        with psycopg.connect(ADMIN_DSN, autocommit=True, connect_timeout=3) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.OperationalError as error:
        message = f"PostgreSQL unavailable ({error})"
        if os.environ.get("LEXGRAPH_REQUIRE_INTEGRATION") == "1":
            pytest.fail(message)
        pytest.skip(message)
    url = f"{ADMIN_DSN.rpartition('/')[0]}/{name}"

    async def migrate() -> None:
        db = Database(url, max_size=2)
        await db.open()
        try:
            await apply_migrations(db)
        finally:
            await db.close()

    _run(migrate())
    yield url
    with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
