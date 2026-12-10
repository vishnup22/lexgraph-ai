"""Live retrieval tests against PostgreSQL, Qdrant and Neo4j (WP05).

``HashingEmbeddings`` is a deterministic TEST DOUBLE (hashed bag of words). It exercises the
dense-retrieval plumbing end to end; it says nothing about semantic retrieval quality.
"""

import hashlib
import math
import os
import re
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import date
from pathlib import Path

import httpx2 as httpx
import pytest

from lexgraph.documents.builder import SourceDocument
from lexgraph.evaluation.benchmark import RetrievalCase, Split
from lexgraph.evaluation.runner import run_retrieval
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.ontology.store import Neo4jGraphStore
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.retrieval.dense import BackendError, QdrantVectorIndex, VectorPoint
from lexgraph.retrieval.indexing import GRAPH_MODEL, Indexer, IndexName
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.types import MetadataFilter, RetrievalMethod
from lexgraph.verification.citations import CitationStatus, check_citations
from lexgraph.verification.lookup import SnapshotDecisionLookup

from .conftest import unavailable

pytestmark = pytest.mark.anyio
FIXTURES = Path(__file__).resolve().parents[4] / "datasets" / "fixtures" / "synthetic"
SourceFactory = Callable[..., SourceDocument]
ANY = MetadataFilter()


class HashingEmbeddings:
    """TEST DOUBLE: deterministic hashed bag-of-words vectors."""

    model_id = "test-hashing-embeddings@1"
    dimensions = 128

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for token in re.findall(r"[a-z]{3,}", text.lower()):
                vector[int(hashlib.sha256(token.encode()).hexdigest(), 16) % self.dimensions] += 1
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


class FailingEmbeddings(HashingEmbeddings):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise BackendError("embedding service unavailable")


@pytest.fixture
async def qdrant() -> AsyncIterator[QdrantVectorIndex]:
    url = os.environ.get("LEXGRAPH_TEST_QDRANT_URL", "http://127.0.0.1:6333/")
    key = os.environ.get("LEXGRAPH_TEST_QDRANT_API_KEY", "lexgraph-dev-only")
    async with httpx.AsyncClient(base_url=url, headers={"api-key": key}, timeout=10) as http:
        try:
            await http.get("readyz")
        except httpx.TransportError as error:
            unavailable("Qdrant", error)
        collection = f"test_{uuid.uuid4().hex[:12]}"
        yield QdrantVectorIndex(http, collection)
        await http.delete(f"collections/{collection}")


TITLES = {  # each fixture's own "Matter of" name (LEX-001 F4 compares cited names to it)
    "B-900001.2": "Example Systems Integration, LLC (SYNTHETIC)",
    "B-900010": "Placeholder Analytics Corporation (SYNTHETIC)",
}


def _source(make_source: SourceFactory, name: str, key: str, decided: date) -> SourceDocument:
    source = make_source((FIXTURES / name).read_text(encoding="utf-8"), source_key=key)
    meta = source.metadata.model_copy(
        update={"docket_numbers": (key,), "decision_date": decided, "title": TITLES[key]}
    )
    return source.model_copy(update={"metadata": meta})


@pytest.fixture
async def corpus(database: Database, make_source: SourceFactory) -> tuple[int, dict[str, str]]:
    """Store alpha (B-900001.2) and beta (B-900010); snapshot both. Returns ids by docket."""
    repo = CorpusRepository(database)
    versions: dict[str, str] = {}
    for name, key, decided in [
        ("decision_alpha.txt", "B-900001.2", date(2026, 3, 3)),
        ("decision_beta.txt", "B-900010", date(2025, 6, 9)),
    ]:
        outcome = normalize_source(_source(make_source, name, key, decided))
        assert isinstance(outcome, AcceptedDocument)
        await repo.store_accepted(outcome)
        versions[key] = outcome.version.version_id
    snapshot = await SnapshotRepository(database).create("retrieval-test", list(versions.values()))
    return snapshot.snapshot_id, versions


async def test_lexical_citation_and_filters(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, versions = corpus
    pg = PostgresRetrieval(database)
    lexical = await pg.lexical("organizational conflict of interest", snapshot_id, ANY, 5)
    assert lexical
    assert all(h.paragraph_id.startswith(versions["B-900010"]) for h in lexical)

    cited = await pg.citation_lookup("see B-900010", snapshot_id, ANY, 50)
    owners = [h.paragraph_id.split("#")[0] for h in cited]
    first_alpha = owners.index(versions["B-900001.2"])
    assert set(owners[:first_alpha]) == {versions["B-900010"]}  # the decision itself first
    assert versions["B-900001.2"] in owners  # then paragraphs citing it
    assert await pg.citation_lookup("no citations here", snapshot_id, ANY, 5) == []

    recent = MetadataFilter(decided_on_or_after=date(2026, 1, 1))
    assert await pg.lexical("organizational conflict", snapshot_id, recent, 5) == []

    other = await SnapshotRepository(database).create("alpha-only", [versions["B-900001.2"]])
    assert await pg.lexical("organizational conflict", other.snapshot_id, ANY, 5) == []


async def test_dense_pipeline_reconciliation_and_stale_hits(
    database: Database, corpus: tuple[int, dict[str, str]], qdrant: QdrantVectorIndex
) -> None:
    snapshot_id, versions = corpus
    indexer = Indexer(database, CorpusRepository(database))
    embeddings = HashingEmbeddings()
    before = await indexer.state.reconcile(IndexName.VECTOR, embeddings.model_id, snapshot_id)
    assert sorted(before.missing) == sorted(versions.values())
    assert (await indexer.sync_vectors(snapshot_id, embeddings, qdrant)).indexed
    after = await indexer.state.reconcile(IndexName.VECTOR, embeddings.model_id, snapshot_id)
    assert after.consistent
    changed = await indexer.state.reconcile(IndexName.VECTOR, "other-model", snapshot_id)
    assert sorted(changed.model_mismatch) == sorted(versions.values())

    ghost = "synthetic:b-999999@" + "f" * 16 + "#p1"
    (vector,) = await embeddings.embed(["organizational conflict of interest impaired"])
    await qdrant.upsert([VectorPoint(paragraph_id=ghost, version_id="gone", vector=vector)])

    backends = RetrievalBackends(PostgresRetrieval(database), embeddings, qdrant)
    pipeline = RetrievalPipeline(backends, RetrievalConfig(final_k=5))
    passages, trace = await pipeline.retrieve(
        ["organizational conflict of interest impaired"], snapshot_id, ANY
    )
    assert passages[0].document_id == "synthetic:b-900010"
    assert RetrievalMethod.DENSE in passages[0].method_ranks
    assert trace.stale_hits_dropped == 1
    assert ghost not in {p.paragraph_id for p in passages}
    assert not trace.degraded


async def test_failed_backend_degrades_visibly(
    database: Database, corpus: tuple[int, dict[str, str]], qdrant: QdrantVectorIndex
) -> None:
    snapshot_id, _ = corpus
    backends = RetrievalBackends(PostgresRetrieval(database), FailingEmbeddings(), qdrant)
    passages, trace = await RetrievalPipeline(backends, RetrievalConfig()).retrieve(
        ["documented evaluation"], snapshot_id, ANY
    )
    assert passages  # lexical still answers
    assert trace.degraded
    assert "embedding service unavailable" in trace.failures[RetrievalMethod.DENSE]


async def test_graph_expansion(
    database: Database, corpus: tuple[int, dict[str, str]], graph: Neo4jGraphStore
) -> None:
    snapshot_id, versions = corpus
    indexer = Indexer(database, CorpusRepository(database))
    await indexer.sync_graph(snapshot_id, graph)
    assert (await indexer.state.reconcile(IndexName.GRAPH, GRAPH_MODEL, snapshot_id)).consistent

    config = RetrievalConfig(
        dense=False, citation_lookup=False, graph_expansion=True, expansion_seeds=1
    )
    pipeline = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database), graph=graph), config
    )
    passages, trace = await pipeline.retrieve(
        ["agency evaluation adequately documented conflict"], snapshot_id, ANY
    )
    expanded = [p for p in passages if RetrievalMethod.GRAPH in p.method_ranks]
    assert expanded, trace
    assert any(p.version_id == versions["B-900001.2"] for p in expanded)  # shares FAR 15.305(a)


class LengthReranker:
    """TEST DOUBLE: scores passages by length, so the expected order is known."""

    model_id = "test-length-reranker"
    fail = False

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        if self.fail:
            raise BackendError("reranker unavailable")
        return [float(len(t)) for t in texts]


async def test_rerank_reorders_head_and_failure_keeps_fused_order(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, _ = corpus
    reranker = LengthReranker()
    config = RetrievalConfig(dense=False, rerank=True, rerank_depth=3)
    pipeline = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database), reranker=reranker), config
    )
    query = ["evaluation documented agency"]
    passages, trace = await pipeline.retrieve(query, snapshot_id, ANY)
    head = passages[:3]
    assert [len(p.text) for p in head] == sorted((len(p.text) for p in head), reverse=True)
    assert [p.method_ranks[RetrievalMethod.RERANK] for p in head] == [1, 2, 3]
    assert not trace.degraded

    reranker.fail = True
    fallback, trace = await pipeline.retrieve(query, snapshot_id, ANY)
    assert trace.failures[RetrievalMethod.RERANK] == "BackendError: reranker unavailable"
    assert [p.fused_score for p in fallback] == sorted(
        (p.fused_score for p in fallback), reverse=True
    )


async def test_snapshot_decision_lookup(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, versions = corpus
    lookup = SnapshotDecisionLookup(database, snapshot_id)
    found = await lookup.find_dockets(["B-900010", "B-999999"])
    assert [r.version_id for r in found["B-900010"]] == [versions["B-900010"]]
    assert "B-999999" not in found
    checks = await check_citations(
        "Placeholder Analytics Corp., B-900010, June 9, 2025; Gone Co., B-999999, May 1, 2020",
        lookup,
    )
    assert [c.status for c in checks] == [CitationStatus.VERIFIED, CitationStatus.NOT_IN_CORPUS]
    other = await SnapshotRepository(database).create("alpha-only", [versions["B-900001.2"]])
    assert (
        await SnapshotDecisionLookup(database, other.snapshot_id).find_dockets(["B-900010"]) == {}
    )


async def test_ablation_runner_runs_configured_and_skips_unconfigured(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, versions = corpus
    pg = PostgresRetrieval(database)
    oci = await pg.lexical("organizational conflict of interest", snapshot_id, ANY, 3)
    case = RetrievalCase(
        case_id="oci",
        split=Split.DEV,
        queries=["organizational conflict of interest"],
        relevant={oci[0].paragraph_id: 2},
    )
    results = {
        r.experiment: r
        for r in await run_retrieval(
            [case], RetrievalBackends(postgres=pg), snapshot_id, ["E1", "E2", "E4"], k=5
        )
    }
    assert results["E1"].status == "ran"
    assert results["E1"].metrics["mrr"] == 1.0
    assert results["E1"].metrics["recall@5"] == 1.0
    assert results["E2"].status == "skipped"
    assert "dense" in (results["E2"].reason or "")
    assert results["E4"].status == "skipped"
    assert versions  # both decisions stored


async def test_every_metadata_filter_is_applied(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, _ = corpus
    pg = PostgresRetrieval(database)
    query = "organizational conflict of interest"
    gao = MetadataFilter(tribunals=("GAO",), document_types=("decision",))
    assert await pg.lexical(query, snapshot_id, gao, 5)
    assert await pg.lexical(query, snapshot_id, MetadataFilter(tribunals=("COFC",)), 5) == []
    other_type = MetadataFilter(document_types=("regulation",))
    assert await pg.lexical(query, snapshot_id, other_type, 5) == []
    before = MetadataFilter(decided_on_or_before=date(2025, 6, 9))
    assert await pg.lexical(query, snapshot_id, before, 5)
    too_early = MetadataFilter(decided_on_or_before=date(2025, 6, 8))
    assert await pg.lexical(query, snapshot_id, too_early, 5) == []
    assert await pg.load_passages([], snapshot_id) == ({}, 0)
