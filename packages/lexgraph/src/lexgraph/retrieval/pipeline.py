"""Configurable retrieval pipeline used by research workflows and by the ablation runner.

Each component is a switch in :class:`RetrievalConfig`, so experiments E1-E5 (PLAN.md) run
the same code with different configurations. Backend failures are recorded in the trace
(``degraded``) and the remaining methods still answer.

Stages:

1. Scope: the PUBLIC versions of the snapshot that the metadata filter admits. Lexical and
   citation search apply the same restrictions in SQL, dense search inside the vector
   index, all before their top-k.
2. First stage: citation, lexical and dense search for every query (multi-query).
3. Load: every hit is re-loaded from PostgreSQL inside the snapshot (stale index entries
   are dropped and counted) and re-checked against the filter (dropped and counted).
4. Second stage (optional, one hop from the best first-stage passages): graph co-citation
   expansion, whose graph pages are filtered before they count, and cited-authority
   search over the decisions those passages cite.
5. Weighted reciprocal rank fusion, deterministic deduplication (same text in the same
   document), optional reranking of the head, the final cut, and optional surrounding
   paragraphs for reading context.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Annotated

import httpx2 as httpx
import psycopg
from neo4j.exceptions import Neo4jError, ServiceUnavailable
from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.errors import LexGraphError
from lexgraph.documents.model import ParagraphKind
from lexgraph.ontology.store import GraphStore, Neighbor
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
    SearchCoverage,
)

_BACKEND_ERRORS = (LexGraphError, httpx.HTTPError, psycopg.Error, Neo4jError, ServiceUnavailable)
Run = Callable[[], Awaitable[list[Hit]]]


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    citation_lookup: bool = True
    lexical: bool = True
    dense: bool = True
    rerank: bool = False
    graph_expansion: bool = False
    cited_authority: bool = False
    ontology_hop: bool = False  # needs the caller's tenant (approved interpretations only)
    candidates_per_method: int = Field(default=50, ge=1, le=500)
    rerank_depth: int = Field(default=50, ge=1, le=200)
    expansion_seeds: int = Field(default=5, ge=1, le=50)
    final_k: int = Field(default=20, ge=1, le=200)
    rrf_k: int = Field(default=60, ge=1)
    # Per-method fusion weights; a method not listed weighs 1.
    method_weights: dict[RetrievalMethod, Annotated[float, Field(ge=0, le=10)]] = Field(
        default_factory=dict
    )
    context_window: int = Field(default=0, ge=0, le=3)  # paragraphs either side of a hit


@dataclass(frozen=True, slots=True)
class RetrievalBackends:
    postgres: PostgresRetrieval
    embeddings: EmbeddingClient | None = None
    vectors: VectorIndex | None = None
    reranker: Reranker | None = None
    graph: GraphStore | None = None


@dataclass(frozen=True, slots=True)
class _Search:
    """One retrieval call: what it may see, and where it records what happened."""

    snapshot_id: int
    flt: MetadataFilter
    trace: RetrievalTrace
    eligible_versions: list[str]
    tenant_id: str | None = None  # whose approved interpretations the ontology hop may use
    examined: set[str] = field(default_factory=set)  # hit ids already loaded and checked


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

    @property
    def config(self) -> RetrievalConfig:
        return self._config

    async def retrieve(
        self,
        queries: Sequence[str],
        snapshot_id: int,
        flt: MetadataFilter,
        tenant_id: str | None = None,
    ) -> tuple[list[Passage], RetrievalTrace]:
        """Scope, search, load, expand, fuse, deduplicate, rerank, cut, add context.

        ``queries[0]`` is the user's question; later entries are reformulations. All of
        them are searched, but reranking scores relevance to the question alone."""
        if not queries:
            raise ValueError("retrieval needs at least the user's question")
        trace = RetrievalTrace(
            query=" | ".join(queries), methods_requested=self._methods(), snapshot_id=snapshot_id
        )
        eligible, trace.coverage.snapshot_versions = await self._b.postgres.scope(snapshot_id, flt)
        trace.coverage.eligible_versions = len(eligible)
        search = _Search(snapshot_id, flt, trace, eligible, tenant_id)
        rankings: list[list[Hit]] = []
        for query in queries:
            rankings.extend(await self._first_stage(query, search))
        loaded = await self._load(rankings, {}, search)
        seeds = [p.paragraph_id for p in self._fuse(rankings, loaded)]
        rankings.extend(await self._second_stage(queries, seeds, search))
        loaded = await self._load(rankings, loaded, search)
        trace.coverage.candidates = len({h.paragraph_id for r in rankings for h in r})
        results = _deduplicate(self._fuse(rankings, loaded), trace.coverage)
        if self._reranker is not None and results:
            results = await self._rerank(self._reranker, queries[0], results, trace)
        results = results[: self._config.final_k]
        trace.coverage.returned_passages = len(results)
        trace.coverage.returned_documents = len({p.document_id for p in results})
        if self._config.context_window and results:
            context = await self._b.postgres.surrounding(
                results, self._config.context_window, snapshot_id
            )
            results = [
                p.model_copy(update={"context": context.get(p.paragraph_id, [])}) for p in results
            ]
        return results, trace

    def _methods(self) -> list[RetrievalMethod]:
        c = self._config
        flags = [
            (c.citation_lookup, RetrievalMethod.CITATION),
            (c.lexical, RetrievalMethod.LEXICAL),
            (c.dense, RetrievalMethod.DENSE),
            (c.graph_expansion, RetrievalMethod.GRAPH),
            (c.cited_authority, RetrievalMethod.CITED_AUTHORITY),
            (c.ontology_hop, RetrievalMethod.ONTOLOGY),
            (c.rerank, RetrievalMethod.RERANK),
        ]
        return [method for enabled, method in flags if enabled]

    async def _first_stage(self, query: str, search: _Search) -> list[list[Hit]]:
        k, pg = self._config.candidates_per_method, self._b.postgres
        sid, flt = search.snapshot_id, search.flt
        runs: list[tuple[RetrievalMethod, Run]] = []
        if self._config.citation_lookup:
            runs.append((RetrievalMethod.CITATION, lambda: pg.citation_lookup(query, sid, flt, k)))
        if self._config.lexical:
            runs.append((RetrievalMethod.LEXICAL, lambda: pg.lexical(query, sid, flt, k)))
        if self._dense_backend is not None:
            embeddings, vectors = self._dense_backend
            versions, kinds = search.eligible_versions, flt.paragraph_kinds
            runs.append(
                (
                    RetrievalMethod.DENSE,
                    lambda: _dense(embeddings, vectors, query, k, (versions, kinds)),
                )
            )
        return [await self._guard(search.trace, method, run) for method, run in runs]

    async def _second_stage(
        self, queries: Sequence[str], fused: list[str], search: _Search
    ) -> list[list[Hit]]:
        """One hop from the best first-stage passages (already loaded and eligible)."""
        seeds = fused[: self._config.expansion_seeds]
        k, pg = self._config.candidates_per_method, self._b.postgres
        runs: list[tuple[RetrievalMethod, Run]] = []
        if self._graph is not None and seeds:
            graph = self._graph

            async def admit(batch: list[Neighbor]) -> list[Neighbor]:
                keys = [n.node.key for n in batch]
                ok = await pg.eligible_paragraphs(keys, search.snapshot_id, search.flt)
                return [n for n in batch if n.node.key in ok]

            coverage = search.trace.coverage
            runs.append(
                (
                    RetrievalMethod.GRAPH,
                    lambda: co_citation_expansion(graph, seeds, admit, k=k, coverage=coverage),
                )
            )
        if self._config.cited_authority and seeds:

            def cited(query: str) -> Run:
                return lambda: pg.cited_authority(seeds, query, search.snapshot_id, search.flt, k)

            runs.extend((RetrievalMethod.CITED_AUTHORITY, cited(q)) for q in queries)
        tenant = search.tenant_id
        if self._config.ontology_hop and tenant is None:
            # Interpretations are per tenant: a search without one cannot use them. Said,
            # never skipped silently (the method was requested).
            search.trace.failures[RetrievalMethod.ONTOLOGY] = "not run: no tenant scope"
        if self._config.ontology_hop and seeds and tenant is not None:
            sid, flt = search.snapshot_id, search.flt
            runs.append(
                (RetrievalMethod.ONTOLOGY, lambda: pg.ontology_hop(seeds, tenant, sid, flt, k))
            )
        search.trace.coverage.hops_run = int(bool(runs))
        return [await self._guard(search.trace, method, run) for method, run in runs]

    async def _load(
        self, rankings: list[list[Hit]], loaded: dict[str, Passage], search: _Search
    ) -> dict[str, Passage]:
        """Load hits not yet examined; drop (and count) stale and filtered-out ones."""
        ids = sorted({h.paragraph_id for r in rankings for h in r} - search.examined)
        search.examined.update(ids)
        passages, stale = await self._b.postgres.load_passages(ids, search.snapshot_id)
        search.trace.stale_hits_dropped += stale
        ok = await self._b.postgres.eligible_paragraphs(
            list(passages), search.snapshot_id, search.flt
        )
        search.trace.coverage.filtered_hits_dropped += len(passages) - len(ok)
        return {**loaded, **{pid: passages[pid] for pid in ok}}

    def _fuse(self, rankings: list[list[Hit]], loaded: dict[str, Passage]) -> list[Passage]:
        fused = reciprocal_rank_fusion(rankings, self._config.rrf_k, self._config.method_weights)
        scores: dict[str, dict[RetrievalMethod, float]] = {}
        for hit in (h for r in rankings for h in r):
            best = scores.setdefault(hit.paragraph_id, {})
            best[hit.method] = max(best.get(hit.method, hit.score), hit.score)
        return [
            loaded[pid].model_copy(
                update={"fused_score": score, "method_ranks": ranks, "method_scores": scores[pid]}
            )
            for pid, score, ranks in fused
            if pid in loaded
        ]

    async def _guard(self, trace: RetrievalTrace, method: RetrievalMethod, run: Run) -> list[Hit]:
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
                update={
                    "method_ranks": {**head[i].method_ranks, RetrievalMethod.RERANK: rank},
                    "method_scores": {**head[i].method_scores, RetrievalMethod.RERANK: scores[i]},
                }
            )
            for rank, i in enumerate(order, start=1)
        ]
        return reranked + results[self._config.rerank_depth :]


def _deduplicate(results: list[Passage], coverage: SearchCoverage) -> list[Passage]:
    """Merge passages with identical text in the same document (e.g. an unchanged paragraph
    in two versions) into the highest-ranked one, which lists the others. Identical text
    in different documents is kept: each is a separate authority."""
    first: dict[tuple[str, str], int] = {}
    kept: list[Passage] = []
    for passage in results:
        key = (passage.document_id, passage.text_sha256)
        if key not in first:
            first[key] = len(kept)
            kept.append(passage)
            continue
        i = first[key]
        kept[i] = kept[i].model_copy(
            update={"duplicates": [*kept[i].duplicates, passage.paragraph_id]}
        )
        coverage.duplicates_merged += 1
    return kept


async def _dense(
    embeddings: EmbeddingClient,
    vectors: VectorIndex,
    query: str,
    k: int,
    scope: tuple[Sequence[str], Sequence[ParagraphKind]],
) -> list[Hit]:
    version_ids, kinds = scope
    if not version_ids or not kinds:
        return []  # nothing the search may see: no model call
    (vector,) = await embeddings.embed([query])
    return await vectors.search(vector, k, version_ids, kinds)
