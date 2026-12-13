"""Composition root: builds every service from settings and owns their lifecycles."""

import asyncio
import contextlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import httpx2 as httpx

from lexgraph.agents import workflow_definitions
from lexgraph.agents.research import AgentServices
from lexgraph.context.conversations import ConversationStore
from lexgraph.context.store import MatterContextStore
from lexgraph.documents.model import DataClassification
from lexgraph.gateway.client import ChatBackend, OpenAICompatibleChat
from lexgraph.gateway.config import GatewayConfig
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.ontology.store import Neo4jGraphStore
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.dense import OpenAICompatibleEmbeddings, QdrantVectorIndex
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.rerank import HttpReranker
from lexgraph.security.store import SecurityRepository
from lexgraph.security.tokens import TokenStore
from lexgraph.workflows.approvals import ApprovalService
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.reviews import ReviewService
from lexgraph.workflows.store import WorkflowStore
from lexgraph_api.settings import Settings

_logger = logging.getLogger("lexgraph.api")
WORKER_IDLE_SECONDS = 2.0


@dataclass
class Container:
    settings: Settings
    database: Database
    security: SecurityRepository
    corpus: CorpusRepository
    snapshots: SnapshotRepository
    workflows: WorkflowStore
    approvals: ApprovalService
    reviews: ReviewService
    context: MatterContextStore
    conversations: ConversationStore
    tokens: TokenStore
    policy: ClassificationPolicy
    search: RetrievalPipeline
    engine: WorkflowEngine | None
    graph: Neo4jGraphStore | None
    clients: list[httpx.AsyncClient] = field(default_factory=list)
    worker: asyncio.Task[None] | None = None

    async def close(self) -> None:
        if self.worker is not None:
            self.worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.worker
        for client in self.clients:
            await client.aclose()
        if self.graph is not None:
            await self.graph.close()
        await self.database.close()


def _client(base_url: str, headers: dict[str, str], timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", headers=headers, timeout=timeout)


def _backends(
    settings: Settings,
    database: Database,
    clients: list[httpx.AsyncClient],
    graph: Neo4jGraphStore | None,
) -> RetrievalBackends:
    backends = RetrievalBackends(PostgresRetrieval(database), graph=graph)
    if settings.dense_enabled:
        key = settings.embeddings_api_key
        embed_http = _client(
            str(settings.embeddings_url),
            {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {},
            60.0,
        )
        qdrant_key = settings.qdrant_api_key
        qdrant_http = _client(
            str(settings.qdrant_url),
            {"api-key": qdrant_key.get_secret_value()} if qdrant_key else {},
            30.0,
        )
        clients += [embed_http, qdrant_http]
        backends = RetrievalBackends(
            backends.postgres,
            OpenAICompatibleEmbeddings(
                embed_http,
                model_id=str(settings.embeddings_model),
                dimensions=int(settings.embeddings_dimensions or 0),
            ),
            QdrantVectorIndex(qdrant_http, settings.qdrant_collection),
            graph=graph,
        )
    if settings.reranker_url and settings.reranker_model:
        rerank_http = _client(settings.reranker_url, {}, 60.0)
        clients.append(rerank_http)
        backends = RetrievalBackends(
            backends.postgres,
            backends.embeddings,
            backends.vectors,
            HttpReranker(rerank_http, model_id=settings.reranker_model),
            graph,
        )
    return backends


def _config(backends: RetrievalBackends, path: Path | None) -> RetrievalConfig:
    """Defaults follow the configured backends; an optional JSON policy file overrides them
    (validated here for keys and ranges, and by the pipeline for methods without a backend)."""
    base = RetrievalConfig(
        dense=backends.vectors is not None,
        rerank=backends.reranker is not None,
        graph_expansion=backends.graph is not None,
    )
    if path is None:
        return base
    overrides = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(overrides, dict):
        raise ValueError(f"{path}: the retrieval policy must be a JSON object")
    return RetrievalConfig.model_validate({**base.model_dump(), **overrides})


async def build_container(settings: Settings, chat: ChatBackend | None = None) -> Container:
    """Build all services. ``chat`` overrides the model backend (tests use a mock).

    If any step fails, everything opened so far is closed before the error propagates
    (regression: an invalid model-route file leaked the database pool and HTTP clients).
    """
    if settings.database_url is None:
        raise RuntimeError("LEXGRAPH_DATABASE_URL is required")
    database = Database(settings.database_url.get_secret_value())
    await database.open()
    graph = None
    clients: list[httpx.AsyncClient] = []
    try:
        if settings.neo4j_uri and settings.neo4j_password:
            graph = Neo4jGraphStore.connect(
                settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password.get_secret_value()
            )
        return _assemble(settings, database, graph, clients, chat)
    except BaseException:
        for client in clients:
            await client.aclose()
        if graph is not None:
            await graph.close()
        await database.close()
        raise


def _assemble(
    settings: Settings,
    database: Database,
    graph: Neo4jGraphStore | None,
    clients: list[httpx.AsyncClient],
    chat: ChatBackend | None,
) -> Container:
    backends = _backends(settings, database, clients, graph)
    search = RetrievalPipeline(backends, _config(backends, settings.retrieval_config_path))
    policy = ClassificationPolicy(
        max_classification=DataClassification(settings.max_classification)
    )
    security = SecurityRepository(database)
    corpus = CorpusRepository(database)
    workflows = WorkflowStore(database)
    engine = None
    if settings.model_routes_path is not None:
        config = GatewayConfig.load(settings.model_routes_path)  # validate before any client
        if chat is None:
            model_http = httpx.AsyncClient(timeout=None)  # per-call timeouts come from routes
            clients.append(model_http)
            chat = OpenAICompatibleChat(model_http)
        gateway = ModelGateway(config, PromptRegistry.builtin(), chat)
        services = AgentServices(gateway, search, corpus, database)
        engine = WorkflowEngine(
            workflows,
            security,
            workflow_definitions(services, policy),
            worker_id=f"api-{os.getpid()}",
            ceiling=settings.run_budget_ceiling,
        )
    approvals = ApprovalService(database, security)
    return Container(
        settings=settings,
        database=database,
        security=security,
        corpus=corpus,
        snapshots=SnapshotRepository(database),
        workflows=workflows,
        approvals=approvals,
        reviews=ReviewService(database, security, approvals, engine),
        context=MatterContextStore(database, security),
        conversations=ConversationStore(database, security),
        tokens=TokenStore(database, security),
        policy=policy,
        search=search,
        engine=engine,
        graph=graph,
        clients=clients,
    )


async def run_worker(engine: WorkflowEngine, idle_seconds: float = WORKER_IDLE_SECONDS) -> None:
    """Execute runnable workflow runs until cancelled. Errors are logged, never fatal."""
    while True:
        try:
            ran = await engine.run_next()
        except Exception:  # a failed claim must not kill the worker; it is logged with trace
            _logger.exception("workflow worker iteration failed")
            ran = None
        if ran is None:
            await asyncio.sleep(idle_seconds)
