"""Container wiring against a live PostgreSQL database. Optional integrations are configured
with unreachable addresses: construction must not contact them (clients connect lazily)."""

import asyncio
import logging
from pathlib import Path

import pytest
from pydantic import SecretStr

from lexgraph.persistence.database import Database
from lexgraph_api.container import build_container, run_worker
from lexgraph_api.settings import Environment, Settings

LOOP = {"loop_factory": asyncio.SelectorEventLoop}


def settings(database_url: str, **extra: object) -> Settings:
    return Settings.model_validate(
        {"environment": Environment.TEST, "database_url": SecretStr(database_url), **extra}
    )


def test_all_optional_integrations_are_wired(database_url: str) -> None:
    configured = settings(
        database_url,
        neo4j_uri="bolt://127.0.0.1:1",
        neo4j_password=SecretStr("unused"),
        qdrant_url="http://127.0.0.1:1",
        qdrant_api_key=SecretStr("unused"),
        embeddings_url="http://127.0.0.1:1/v1",
        embeddings_model="embed-test",
        embeddings_dimensions=8,
        embeddings_api_key=SecretStr("unused"),
        reranker_url="http://127.0.0.1:1",
        reranker_model="rerank-test",
    )

    async def check() -> None:
        container = await build_container(configured)
        backends = container.search.backends
        try:
            assert container.graph is not None
            assert backends.embeddings is not None
            assert backends.vectors is not None
            assert backends.reranker is not None
            assert len(container.clients) == 3  # embeddings, qdrant, reranker
            assert container.engine is None  # no model routes configured
        finally:
            await container.close()

    asyncio.run(check(), **LOOP)


def test_failed_construction_closes_what_it_opened(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: an invalid route file used to leak the database pool and HTTP clients."""
    routes = tmp_path / "routes.json"
    routes.write_text('{"routes": {}}', encoding="utf-8")
    closed: list[str] = []
    original = Database.close

    async def tracking_close(self: Database) -> None:
        closed.append("database")
        await original(self)

    monkeypatch.setattr(Database, "close", tracking_close)
    broken = settings(
        database_url,
        model_routes_path=routes,
        reranker_url="http://127.0.0.1:1",
        reranker_model="r",
    )
    with pytest.raises(ValueError, match="routes"):
        asyncio.run(build_container(broken), **LOOP)
    assert closed == ["database"]


def test_build_requires_a_database_url() -> None:
    with pytest.raises(RuntimeError, match="LEXGRAPH_DATABASE_URL"):
        asyncio.run(build_container(Settings(environment=Environment.TEST)), **LOOP)


class FlakyEngine:
    def __init__(self) -> None:
        self.calls = 0

    async def run_next(self) -> None:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("claim failed")


def test_worker_survives_iteration_errors(caplog: pytest.LogCaptureFixture) -> None:
    engine = FlakyEngine()

    async def drive() -> None:
        task = asyncio.create_task(run_worker(engine, idle_seconds=0.001))  # type: ignore[arg-type]
        while engine.calls < 3:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with caplog.at_level(logging.ERROR, logger="lexgraph.api"):
        asyncio.run(drive(), **LOOP)
    assert engine.calls >= 3
    assert "workflow worker iteration failed" in caplog.text
