"""Configurable retrieval pipeline used by research workflows and by the ablation runner.

Each component is a switch in :class:`RetrievalConfig`, so experiments E1-E5 (PLAN.md) run
the same code with different configurations. Backend failures are recorded in the trace
(``degraded``) and the remaining methods still answer. Every result is re-loaded from
PostgreSQL inside the snapshot; stale index hits are dropped and counted.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import httpx2 as httpx
import psycopg
from neo4j.exceptions import Neo4jError, ServiceUnavailable
from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.errors import LexGraphError
from lexgraph.ontology.store import GraphStore
from lexgraph.retrieval.dense import EmbeddingClient, VectorIndex
from lexgraph.retrieval.expansion import co_citation_expansion
from lexgraph.retrieval.fusion import reciprocal_rank_fusion
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.rerank import Reranker
from lexgraph.retrieval.types import (
    Hit,
    MetadataFilter,
    Passage,
    RetrievalMethod,
    RetrievalTrace,
)

_BACKEND_ERRORS = (LexGraphError, httpx.HTTPError, psycopg.Error, Neo4jError, ServiceUnavailable)


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    citation_lookup: bool = True
    lexical: bool = True
    dense: bool = True
    rerank: bool = False
    graph_expansion: bool = False
    candidates_per_method: int = Field(default=50, ge=1, le=500)
    rerank_depth: int = Field(default=50, ge=1, le=200)
    expansion_seeds: int = Field(default=5, ge=1, le=50)
    final_k: int = Field(default=20, ge=1, le=200)
    rrf_k: int = Field(default=60, ge=1)


@dataclass(frozen=True, slots=True)
class RetrievalBackends:
    postgres: PostgresRetrieval
    embeddings: EmbeddingClient | None = None
    vectors: VectorIndex | None = None
    reranker: Reranker | None = None
    graph: GraphStore | None = None


class RetrievalPipeline:
    def __init__(self, backends: RetrievalBackends, config: RetrievalConfig) -> None:
        self._b = backends
        self._config = config
        missing = [
            name
            for name, enabled, backend in (
                ("dense", config.dense, backends.embeddings and backends.vectors),
                ("rerank", config.rerank, backends.reranker),
                ("graph_expansion", config.graph_expansion, backends.graph),
            )
            if enabled and not backend
        ]
        if missing:
            raise ValueError(f"enabled components have no backend: {missing}")
        # Optional backends are kept only when their component is enabled.
        self._dense_backend = (
            (backends.embeddings, backends.vectors)
            if config.dense and backends.embeddings and backends.vectors
            else None
        )
        self._reranker = backends.reranker if config.rerank else None
        self._graph = backends.graph if config.graph_expansion else None

    @property
    def backends(self) -> RetrievalBackends:
        return self._b

    async def retrieve(
        self, queries: Sequence[str], snapshot_id: int, flt: MetadataFilter
    ) -> tuple[list[Passage], RetrievalTrace]:
        """Run every enabled method for every query (multi-query), fuse, expand, rerank."""
        trace = RetrievalTrace(
            query=" | ".join(queries), methods_requested=self._methods(), snapshot_id=snapshot_id
        )
        rankings: list[list[Hit]] = []
        for query in queries:
            rankings.extend(await self._first_stage(query, snapshot_id, flt, trace))
        fused = reciprocal_rank_fusion(rankings, self._config.rrf_k)
        if self._graph is not None and fused:
            graph = self._graph
            seeds = [pid for pid, _score, _ranks in fused[: self._config.expansion_seeds]]
            k = self._config.candidates_per_method
            expansion = await self._guard(
                trace, RetrievalMethod.GRAPH, lambda: co_citation_expansion(graph, seeds, k=k)
            )
            fused = reciprocal_rank_fusion([*rankings, expansion], self._config.rrf_k)
        ids = [pid for pid, _score, _ranks in fused]
        passages, stale = await self._b.postgres.load_passages(ids, snapshot_id)
        trace.stale_hits_dropped = stale
        results = [
            passages[pid].model_copy(update={"fused_score": score, "method_ranks": ranks})
            for pid, score, ranks in fused
            if pid in passages
        ]
        if self._reranker is not None and results:
            results = await self._rerank(self._reranker, " ".join(queries), results, trace)
        return results[: self._config.final_k], trace

    def _methods(self) -> list[RetrievalMethod]:
        c = self._config
        flags = [
            (c.citation_lookup, RetrievalMethod.CITATION),
            (c.lexical, RetrievalMethod.LEXICAL),
            (c.dense, RetrievalMethod.DENSE),
            (c.graph_expansion, RetrievalMethod.GRAPH),
            (c.rerank, RetrievalMethod.RERANK),
        ]
        return [method for enabled, method in flags if enabled]

    async def _first_stage(
        self, query: str, snapshot_id: int, flt: MetadataFilter, trace: RetrievalTrace
    ) -> list[list[Hit]]:
        k, pg = self._config.candidates_per_method, self._b.postgres
        runs: list[tuple[RetrievalMethod, Callable[[], Awaitable[list[Hit]]]]] = []
        if self._config.citation_lookup:
            runs.append(
                (RetrievalMethod.CITATION, lambda: pg.citation_lookup(query, snapshot_id, flt, k))
            )
        if self._config.lexical:
            runs.append((RetrievalMethod.LEXICAL, lambda: pg.lexical(query, snapshot_id, flt, k)))
        if self._dense_backend is not None:
            embeddings, vectors = self._dense_backend
            runs.append((RetrievalMethod.DENSE, lambda: _dense(embeddings, vectors, query, k)))
        return [await self._guard(trace, method, run) for method, run in runs]

    async def _guard(
        self,
        trace: RetrievalTrace,
        method: RetrievalMethod,
        run: Callable[[], Awaitable[list[Hit]]],
    ) -> list[Hit]:
        try:
            hits = await run()
        except _BACKEND_ERRORS as error:
            trace.failures[method] = f"{type(error).__name__}: {error}"
            return []
        trace.hits_per_method[method] = trace.hits_per_method.get(method, 0) + len(hits)
        return hits

    async def _rerank(
        self, reranker: Reranker, query: str, results: list[Passage], trace: RetrievalTrace
    ) -> list[Passage]:
        head = results[: self._config.rerank_depth]
        try:
            scores = await reranker.scores(query, [p.text for p in head])
        except _BACKEND_ERRORS as error:
            trace.failures[RetrievalMethod.RERANK] = f"{type(error).__name__}: {error}"
            return results
        order = sorted(range(len(head)), key=lambda i: (-scores[i], head[i].paragraph_id))
        reranked = [
            head[i].model_copy(
                update={"method_ranks": {**head[i].method_ranks, RetrievalMethod.RERANK: rank}}
            )
            for rank, i in enumerate(order, start=1)
        ]
        return reranked + results[self._config.rerank_depth :]


async def _dense(
    embeddings: EmbeddingClient, vectors: VectorIndex, query: str, k: int
) -> list[Hit]:
    (vector,) = await embeddings.embed([query])
    return await vectors.search(vector, k)
