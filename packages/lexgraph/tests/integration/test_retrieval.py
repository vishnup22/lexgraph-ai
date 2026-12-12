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
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2 as httpx
import pytest

from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification, ParagraphKind
from lexgraph.evaluation.benchmark import RetrievalCase, Split
from lexgraph.evaluation.runner import run_retrieval
from lexgraph.ingestion.pipeline import AcceptedDocument, NormalizationConfig, normalize_source
from lexgraph.ontology.deterministic import decision_graph
from lexgraph.ontology.store import Neo4jGraphStore
from lexgraph.persistence.corpus import CorpusRepository, _insert_acquisition, _insert_version
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.dense import BackendError, QdrantVectorIndex, VectorPoint
from lexgraph.retrieval.indexing import GRAPH_MODEL, Indexer, IndexName, vector_model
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
NOW = datetime(2026, 12, 9, tzinfo=UTC)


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
    before = await indexer.state.reconcile(IndexName.VECTOR, vector_model(embeddings), snapshot_id)
    assert sorted(before.missing) == sorted(versions.values())
    assert (await indexer.sync_vectors(snapshot_id, embeddings, qdrant)).indexed
    after = await indexer.state.reconcile(IndexName.VECTOR, vector_model(embeddings), snapshot_id)
    assert after.consistent
    changed = await indexer.state.reconcile(IndexName.VECTOR, "other-model", snapshot_id)
    assert sorted(changed.model_mismatch) == sorted(versions.values())

    # LEX-002: the index only searches versions the query may see, before its top-k, so an
    # entry of another version never takes a slot; an entry of a visible version whose
    # paragraph is gone is still dropped at load and counted.
    beta = versions["B-900010"]
    (vector,) = await embeddings.embed(["organizational conflict of interest impaired"])
    outside = "synthetic:b-999999@" + "f" * 16 + "#p1"
    ghost = f"{beta}#p9999"
    await qdrant.upsert(
        [
            VectorPoint(
                paragraph_id=outside,
                version_id="synthetic:b-999999@" + "f" * 16,
                kind=ParagraphKind.BODY,
                vector=vector,
            ),
            VectorPoint(
                paragraph_id=ghost, version_id=beta, kind=ParagraphKind.BODY, vector=vector
            ),
        ]
    )
    alpha = versions["B-900001.2"]
    body = (ParagraphKind.BODY, ParagraphKind.FOOTNOTE)
    only_alpha = await qdrant.search(vector, 3, [alpha], body)
    assert len(only_alpha) == 3
    assert all(h.paragraph_id.startswith(alpha) for h in only_alpha)
    assert await qdrant.search(vector, 3, [], body) == []
    assert await qdrant.search(vector, 3, [alpha], ()) == []

    backends = RetrievalBackends(PostgresRetrieval(database), embeddings, qdrant)
    pipeline = RetrievalPipeline(backends, RetrievalConfig(final_k=5))
    passages, trace = await pipeline.retrieve(
        ["organizational conflict of interest impaired"], snapshot_id, ANY
    )
    assert passages[0].document_id == "synthetic:b-900010"
    assert RetrievalMethod.DENSE in passages[0].method_ranks
    assert trace.stale_hits_dropped == 1
    assert {ghost, outside}.isdisjoint(p.paragraph_id for p in passages)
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

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        self.queries.append(query)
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

    # LEX-002 review: the reranker judges relevance to the user's question, not to the
    # question concatenated with its reformulations.
    reranker.queries.clear()
    await pipeline.retrieve([*query, "protest sustained", "award decision"], snapshot_id, ANY)
    assert reranker.queries == query
    with pytest.raises(ValueError, match="question"):
        await pipeline.retrieve([], snapshot_id, ANY)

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


# --- LEX-002: retrieval intelligence ------------------------------------------------------


async def test_passages_trace_to_the_immutable_source_with_context(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, versions = corpus
    repo = CorpusRepository(database)
    config = RetrievalConfig(dense=False, context_window=1, final_k=5)
    pipeline = RetrievalPipeline(RetrievalBackends(PostgresRetrieval(database)), config)
    passages, trace = await pipeline.retrieve(["agency evaluation documented"], snapshot_id, ANY)
    assert passages
    for passage in passages:
        version = await repo.load_version(passage.version_id)
        assert version is not None
        assert passage.version_id in versions.values()
        assert passage.document_id == version.document_id
        assert version.raw_text[passage.start : passage.end] == passage.text
        assert sha256_text(passage.text) == passage.text_sha256
        assert passage.paragraph_id == f"{passage.version_id}#p{passage.ordinal}"
        assert (passage.tribunal, passage.jurisdiction) == ("GAO", "US-federal")
        assert RetrievalMethod.LEXICAL in passage.method_scores
        # Surrounding paragraphs: same version, neighbours only, exact source spans.
        expected = {passage.ordinal - 1, passage.ordinal + 1} & set(
            range(1, len(version.paragraphs) + 1)
        )
        assert {c.ordinal for c in passage.context} == expected
        for c in passage.context:
            assert version.raw_text[c.start : c.end] == c.text
            assert c.paragraph_id == f"{passage.version_id}#p{c.ordinal}"
    assert trace.coverage.snapshot_versions == trace.coverage.eligible_versions == 2
    assert trace.coverage.candidates >= len(passages)


@pytest.mark.parametrize(
    ("flt", "eligible"),
    [
        (MetadataFilter(jurisdictions=("US-federal",)), 2),
        (MetadataFilter(jurisdictions=("US-CA",)), 0),
        (MetadataFilter(tribunals=("COFC",)), 0),
        (MetadataFilter(decided_on_or_after=date(2026, 1, 1)), 1),
    ],
)
async def test_filters_apply_to_every_method_before_top_k(
    database: Database,
    corpus: tuple[int, dict[str, str]],
    qdrant: QdrantVectorIndex,
    flt: MetadataFilter,
    eligible: int,
) -> None:
    """Dense search is restricted inside the index; with nothing eligible it is not even
    called (the failing test-double embeddings would otherwise be recorded as a failure)."""
    snapshot_id, versions = corpus
    embeddings = HashingEmbeddings()
    await Indexer(database, CorpusRepository(database)).sync_vectors(
        snapshot_id, embeddings, qdrant
    )
    backends = RetrievalBackends(
        PostgresRetrieval(database), embeddings if eligible else FailingEmbeddings(), qdrant
    )
    passages, trace = await RetrievalPipeline(backends, RetrievalConfig()).retrieve(
        ["organizational conflict agency evaluation documented"], snapshot_id, flt
    )
    assert trace.coverage.eligible_versions == eligible
    assert trace.coverage.snapshot_versions == 2
    assert not trace.degraded
    if not eligible:
        assert passages == []
        return
    allowed = await PostgresRetrieval(database).scope(snapshot_id, flt)
    assert {p.version_id for p in passages} <= set(allowed[0])
    assert any(RetrievalMethod.DENSE in p.method_ranks for p in passages)
    assert versions


async def test_cited_authority_hop(database: Database, corpus: tuple[int, dict[str, str]]) -> None:
    """Multi-hop: from a passage to the paragraphs of the decisions it cites."""
    snapshot_id, versions = corpus
    alpha, beta = versions["B-900001.2"], versions["B-900010"]
    pg = PostgresRetrieval(database)
    citing = [
        h.paragraph_id
        for h in await pg.citation_lookup("B-900010", snapshot_id, ANY, 50)
        if h.paragraph_id.startswith(alpha)
    ]
    assert citing
    query = "organizational conflict of interest"
    hop = await pg.cited_authority(citing, query, snapshot_id, ANY, 5)
    assert hop
    assert all(h.paragraph_id.startswith(beta) for h in hop)
    assert all(h.method is RetrievalMethod.CITED_AUTHORITY for h in hop)
    assert (
        await pg.cited_authority(citing, query, snapshot_id, MetadataFilter(tribunals=("COFC",)), 5)
        == []
    )
    assert await pg.cited_authority([], query, snapshot_id, ANY, 5) == []
    assert await pg.cited_authority([f"{alpha}#p1"], query, snapshot_id, ANY, 5) == []
    other = await SnapshotRepository(database).create("alpha-only", [alpha])
    assert await pg.cited_authority(citing, query, other.snapshot_id, ANY, 5) == []

    # In the pipeline the hop starts from the best first-stage passage: here alpha's
    # paragraph citing B-900010 (the only match for the first query; it wins the rank-1 tie
    # with the second query's best match by paragraph id).
    config = RetrievalConfig(
        dense=False, citation_lookup=False, cited_authority=True, expansion_seeds=1
    )
    pipeline = RetrievalPipeline(RetrievalBackends(pg), config)
    passages, trace = await pipeline.retrieve(
        ["reevaluate proposals statutes", "impaired objectivity"], snapshot_id, ANY
    )
    assert trace.coverage.hops_run == 1
    assert trace.hits_per_method[RetrievalMethod.CITED_AUTHORITY] > 0
    hopped = [p for p in passages if RetrievalMethod.CITED_AUTHORITY in p.method_ranks]
    assert hopped
    assert all(p.version_id == beta for p in hopped)


async def _legacy_confidential(
    database: Database, make_source: SourceFactory, name: str, key: str
) -> AcceptedDocument:
    """A CONFIDENTIAL decision stored before LEX-001 (written directly, bypassing the
    repository, which now refuses it)."""
    permissive = NormalizationConfig(
        policy=ClassificationPolicy(max_classification=DataClassification.PRIVILEGED)
    )
    source = make_source(
        (FIXTURES / name).read_text(encoding="utf-8"),
        source_key=key,
        classification=DataClassification.CONFIDENTIAL,
    )
    secret = normalize_source(source, permissive)
    assert isinstance(secret, AcceptedDocument)
    async with database.transaction() as conn:
        await conn.execute(
            "INSERT INTO source_documents (document_id, source_system, source_key)"
            " VALUES (%s, 'synthetic', %s)",
            (secret.version.document_id, key.lower()),
        )
        await _insert_version(conn, secret)
        await _insert_acquisition(conn, secret.version)
    return secret


async def test_non_public_versions_are_not_counted_indexed_or_kept(
    database: Database,
    make_source: SourceFactory,
    corpus: tuple[int, dict[str, str]],
    qdrant: QdrantVectorIndex,
) -> None:
    """LEX-001 review P2-D, fixed in LEX-002: a non-PUBLIC version in a snapshot is not
    counted as searched, not reported missing, and legacy index entries for it are purged."""
    _snapshot_id, versions = corpus
    secret = await _legacy_confidential(database, make_source, "decision_beta.txt", "B-900077")
    secret_id = secret.version.version_id
    snapshot = await SnapshotRepository(database).create("mixed", [*versions.values(), secret_id])
    pg = PostgresRetrieval(database)
    eligible, public = await pg.scope(snapshot.snapshot_id, ANY)
    assert (sorted(eligible), public) == (sorted(versions.values()), 2)

    indexer = Indexer(database, CorpusRepository(database))
    embeddings = HashingEmbeddings()
    status = await indexer.state.reconcile(
        IndexName.VECTOR, vector_model(embeddings), snapshot.snapshot_id
    )
    assert secret_id not in status.missing
    # A vector written for it before LEX-001 ...
    (vector,) = await embeddings.embed(["organizational conflict of interest"])
    leaked = secret.version.paragraphs[0].paragraph_id
    await qdrant.ensure_collection(embeddings.dimensions)
    await qdrant.upsert(
        [
            VectorPoint(
                paragraph_id=leaked, version_id=secret_id, kind=ParagraphKind.BODY, vector=vector
            )
        ]
    )
    await indexer.state.record(IndexName.VECTOR, secret_id, vector_model(embeddings), 1)
    stale = await indexer.state.reconcile(
        IndexName.VECTOR, vector_model(embeddings), snapshot.snapshot_id
    )
    assert stale.withheld == [secret_id]
    assert not stale.consistent
    # ... is purged by the next sync.
    report = await indexer.sync_vectors(snapshot.snapshot_id, embeddings, qdrant)
    assert report.purged == [secret_id]
    assert await qdrant.search(vector, 50, [secret_id], tuple(ParagraphKind)) == []
    final = await indexer.state.reconcile(
        IndexName.VECTOR, vector_model(embeddings), snapshot.snapshot_id
    )
    assert final.consistent


async def test_legacy_non_public_graph_is_purged(
    database: Database,
    make_source: SourceFactory,
    corpus: tuple[int, dict[str, str]],
    graph: Neo4jGraphStore,
) -> None:
    snapshot_id, _versions = corpus
    secret = await _legacy_confidential(database, make_source, "decision_beta.txt", "B-900078")
    indexer = Indexer(database, CorpusRepository(database))
    nodes, edges = decision_graph(secret.version, secret.citations, lambda _k: None, NOW)
    await graph.replace_document_graph(secret.version.document_id, nodes, edges)
    await indexer.state.record(IndexName.GRAPH, secret.version.version_id, GRAPH_MODEL, 1)
    first = secret.version.paragraphs[0].paragraph_id
    assert await graph.get_node(first) is not None
    report = await indexer.sync_graph(snapshot_id, graph)
    assert secret.version.version_id in report.purged
    assert await graph.get_node(first) is None
    status = await indexer.state.reconcile(IndexName.GRAPH, GRAPH_MODEL, snapshot_id)
    assert status.withheld == []


async def test_graph_expansion_respects_filters(
    database: Database, corpus: tuple[int, dict[str, str]], graph: Neo4jGraphStore
) -> None:
    """Expansion candidates outside the filter are rejected page by page, never returned."""
    snapshot_id, versions = corpus
    await Indexer(database, CorpusRepository(database)).sync_graph(snapshot_id, graph)
    config = RetrievalConfig(dense=False, citation_lookup=False, graph_expansion=True)
    pipeline = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database), graph=graph), config
    )
    beta_only = MetadataFilter(decided_on_or_before=date(2025, 12, 31))
    passages, trace = await pipeline.retrieve(
        ["agency evaluation adequately documented conflict"], snapshot_id, beta_only
    )
    assert passages
    assert {p.version_id for p in passages} == {versions["B-900010"]}
    assert trace.coverage.hops_run == 1
    assert RetrievalMethod.GRAPH in trace.hits_per_method
    assert not trace.degraded


async def test_dense_kind_filter_is_applied_inside_the_index(
    database: Database, corpus: tuple[int, dict[str, str]], qdrant: QdrantVectorIndex
) -> None:
    """LEX-002 review (F5): excluded paragraph kinds (headings) are filtered inside the vector
    index, so they never take a dense slot; vectors written without a kind are rebuilt."""
    snapshot_id, versions = corpus
    embeddings = HashingEmbeddings()
    indexer = Indexer(database, CorpusRepository(database))
    await indexer.sync_vectors(snapshot_id, embeddings, qdrant)
    (vector,) = await embeddings.embed(["decision protest matter digest"])
    every = list(versions.values())
    headings = await qdrant.search(vector, 50, every, (ParagraphKind.HEADING,))
    assert headings  # the fixtures do contain headings ...
    kinds = {
        p.paragraph_id: p.kind
        for v in await CorpusRepository(database).load_versions(every)
        for p in v.paragraphs
    }
    assert {kinds[h.paragraph_id] for h in headings} == {ParagraphKind.HEADING}
    body = await qdrant.search(vector, 50, every, (ParagraphKind.BODY,))
    assert body
    assert {kinds[h.paragraph_id] for h in body} == {ParagraphKind.BODY}
    # ... and the default filter never lets one take a dense slot.
    config = RetrievalConfig(citation_lookup=False, lexical=False)
    pipeline = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database), embeddings, qdrant), config
    )
    passages, trace = await pipeline.retrieve(["decision protest matter digest"], snapshot_id, ANY)
    assert passages
    assert trace.coverage.filtered_hits_dropped == 0
    assert all(p.kind is not ParagraphKind.HEADING for p in passages)
    # An index written before the kind was in the payload is a model mismatch: rebuilt.
    for version_id in every:
        await indexer.state.record(IndexName.VECTOR, version_id, embeddings.model_id, 1)
    stale = await indexer.state.reconcile(IndexName.VECTOR, vector_model(embeddings), snapshot_id)
    assert sorted(stale.model_mismatch) == sorted(every)
    assert (await indexer.sync_vectors(snapshot_id, embeddings, qdrant)).indexed


async def test_surrounding_context_never_leaves_the_passage_version_or_snapshot(
    database: Database, corpus: tuple[int, dict[str, str]]
) -> None:
    snapshot_id, versions = corpus
    pg = PostgresRetrieval(database)
    loaded, _ = await pg.load_passages([f"{versions['B-900010']}#p3"], snapshot_id)
    passage = loaded[f"{versions['B-900010']}#p3"]
    context = await pg.surrounding([passage], 2, snapshot_id)
    assert {c.paragraph_id for c in context[passage.paragraph_id]} == {
        f"{passage.version_id}#p{n}" for n in (1, 2, 4, 5)
    }
    # The same passage seen from a snapshot without its version gets no context.
    other = await SnapshotRepository(database).create("alpha-only", [versions["B-900001.2"]])
    assert await pg.surrounding([passage], 2, other.snapshot_id) == {}
    assert await pg.surrounding([passage], 0, snapshot_id) == {}


async def test_index_cleanup_keeps_versions_of_historical_snapshots(
    database: Database, corpus: tuple[int, dict[str, str]], qdrant: QdrantVectorIndex
) -> None:
    """Syncing a newer snapshot never removes vectors a historical snapshot (rollback) needs:
    only model-mismatched versions in the synced snapshot and non-PUBLIC versions are removed."""
    snapshot_id, versions = corpus
    embeddings = HashingEmbeddings()
    indexer = Indexer(database, CorpusRepository(database))
    await indexer.sync_vectors(snapshot_id, embeddings, qdrant)
    newer = await SnapshotRepository(database).create("alpha-only", [versions["B-900001.2"]])
    report = await indexer.sync_vectors(newer.snapshot_id, embeddings, qdrant)
    assert (report.indexed, report.purged) == ([], [])
    status = await indexer.state.reconcile(
        IndexName.VECTOR, vector_model(embeddings), newer.snapshot_id
    )
    assert status.extra == [versions["B-900010"]]  # reported, not deleted
    (vector,) = await embeddings.embed(["organizational conflict of interest"])
    kinds = tuple(ParagraphKind)
    assert await qdrant.search(vector, 5, [versions["B-900010"]], kinds)
    old = await indexer.state.reconcile(IndexName.VECTOR, vector_model(embeddings), snapshot_id)
    assert old.consistent
