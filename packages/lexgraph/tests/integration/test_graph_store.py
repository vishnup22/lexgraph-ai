"""Live Neo4j tests for the graph store (WP04)."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification
from lexgraph.ingestion.pipeline import AcceptedDocument, NormalizationConfig, normalize_source
from lexgraph.ontology.deterministic import decision_graph
from lexgraph.ontology.schema import (
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    Node,
    NodeType,
    RelationType,
    ReviewStatus,
)
from lexgraph.ontology.store import Direction, Neo4jGraphStore
from lexgraph.persistence.corpus import CorpusRepository, _insert_acquisition, _insert_version
from lexgraph.persistence.database import Database
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.expansion import shared_neighbors

from .conftest import delete_test_nodes

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 8, tzinfo=UTC)
SourceFactory = Callable[..., SourceDocument]
FIXTURES = Path(__file__).resolve().parents[4] / "datasets" / "fixtures" / "synthetic"


def _accepted(make_source: SourceFactory, text: str, key: str) -> AcceptedDocument:
    outcome = normalize_source(make_source(text, source_key=key))
    assert isinstance(outcome, AcceptedDocument)
    return outcome


async def test_document_graph_round_trip(
    graph: Neo4jGraphStore, alpha_text: str, make_source: SourceFactory
) -> None:
    key = f"B-9{uuid.uuid4().int % 10**5:05d}"
    accepted = _accepted(make_source, alpha_text, key)
    nodes, edges = decision_graph(accepted.version, accepted.citations, lambda _k: None, NOW)
    await graph.replace_document_graph(accepted.version.document_id, nodes, edges)
    await graph.replace_document_graph(accepted.version.document_id, nodes, edges)  # idempotent

    paragraphs = await graph.neighbors(
        accepted.version.document_id, Direction.OUT, [RelationType.HAS_PARAGRAPH], limit=500
    )
    assert len(paragraphs) == len(accepted.version.paragraphs)
    # Authority nodes are shared with any other data in the database: scope to this test.
    citing = [
        n
        for n in await graph.neighbors("usc:31/3554(b)(1)", Direction.IN, [RelationType.CITES])
        if n.node.key.startswith(accepted.version.version_id)
    ]
    assert len(citing) == 1
    assert citing[0].provenance.method is ExtractionMethod.DETERMINISTIC
    assert citing[0].provenance.evidence_ids == next(
        e.provenance.evidence_ids for e in edges if e.target == "usc:31/3554(b)(1)"
    )
    node = await graph.get_node("usc:31/3554(b)(1)")
    assert node is not None
    assert node.type is NodeType.STATUTE
    assert await graph.get_node("no-such-node") is None


async def test_reindex_preserves_interpretive_edges(
    graph: Neo4jGraphStore, alpha_text: str, make_source: SourceFactory
) -> None:
    accepted = _accepted(make_source, alpha_text, f"B-9{uuid.uuid4().int % 10**5:05d}")
    holding_key = f"test-holding-{uuid.uuid4().hex[:12]}"
    decision = accepted.version.document_id
    nodes, edges = decision_graph(accepted.version, accepted.citations, lambda _k: None, NOW)
    await graph.replace_document_graph(decision, nodes, edges)
    paragraph = accepted.version.paragraphs[-4].paragraph_id
    holding = Node(
        key=holding_key,
        type=NodeType.HOLDING,
        label="Undocumented evaluation is unreasonable",
        method=ExtractionMethod.MACHINE_EXTRACTED,
        review_status=ReviewStatus.UNREVIEWED,
    )
    edge = Edge(
        source=decision,
        source_type=NodeType.DECISION,
        relation=RelationType.HAS_HOLDING,
        target=holding_key,
        target_type=NodeType.HOLDING,
        provenance=EdgeProvenance(
            method=ExtractionMethod.MACHINE_EXTRACTED,
            review_status=ReviewStatus.UNREVIEWED,
            evidence_ids=(paragraph,),
            extraction_run_id="run-1",
            model_id="m",
            prompt_version="holdings@1",
            created_at=NOW,
        ),
    )
    await graph.add_interpretive([holding], [edge])
    await graph.replace_document_graph(decision, nodes, edges)
    holdings = await graph.neighbors(decision, Direction.OUT, [RelationType.HAS_HOLDING])
    assert [h.node.key for h in holdings] == [holding_key]
    assert holdings[0].provenance.review_status is ReviewStatus.UNREVIEWED
    with pytest.raises(ValueError, match="deterministic edges"):
        await graph.add_interpretive([], edges[:1])


async def test_cleanup_removes_only_test_nodes(graph: Neo4jGraphStore) -> None:
    foreign = f"other:keep-{uuid.uuid4().hex[:12]}"
    mine = f"test-node-{uuid.uuid4().hex[:12]}"
    for key in (foreign, mine):
        await graph._driver.execute_query("CREATE (:Concept {key: $key})", key=key)
    try:
        await delete_test_nodes(graph)
        records, _, _ = await graph._driver.execute_query(
            "MATCH (n) WHERE n.key IN $keys RETURN n.key AS key", keys=[foreign, mine]
        )
        assert [r["key"] for r in records] == [foreign]
    finally:
        await graph._driver.execute_query("MATCH (n {key: $key}) DELETE n", key=foreign)


def _key() -> str:
    return f"B-9{uuid.uuid4().int % 10**5:05d}"


def _holding(key: str, issue: str, paragraph_id: str) -> tuple[Node, Edge]:
    """A machine-extracted holding that addresses ``issue``, evidenced by a paragraph."""
    node = Node(
        key=key,
        type=NodeType.HOLDING,
        label=f"holding {key}",
        method=ExtractionMethod.MACHINE_EXTRACTED,
        review_status=ReviewStatus.UNREVIEWED,
    )
    edge = Edge(
        source=key,
        source_type=NodeType.HOLDING,
        relation=RelationType.ADDRESSES,
        target=issue,
        target_type=NodeType.LEGAL_ISSUE,
        provenance=EdgeProvenance(
            method=ExtractionMethod.MACHINE_EXTRACTED,
            review_status=ReviewStatus.UNREVIEWED,
            evidence_ids=(paragraph_id,),
            extraction_run_id="run-1",
            model_id="m",
            prompt_version="issues@1",
            created_at=NOW,
        ),
    )
    return node, edge


async def _legacy_confidential(
    database: Database, make_source: SourceFactory, key: str | None = None
) -> AcceptedDocument:
    """A CONFIDENTIAL decision stored before LEX-001 (written directly, bypassing the
    repository, which now refuses it)."""
    permissive = NormalizationConfig(
        policy=ClassificationPolicy(max_classification=DataClassification.PRIVILEGED)
    )
    text = (FIXTURES / "decision_beta.txt").read_text(encoding="utf-8")
    source = make_source(
        text, source_key=key or _key(), classification=DataClassification.CONFIDENTIAL
    )
    secret = normalize_source(source, permissive)
    assert isinstance(secret, AcceptedDocument)
    document_id = secret.version.document_id
    async with database.transaction() as conn:
        await conn.execute(
            "INSERT INTO source_documents (document_id, source_system, source_key)"
            " VALUES (%s, 'synthetic', %s)",
            (document_id, document_id.split(":", 1)[1]),
        )
        await _insert_version(conn, secret)
        await _insert_acquisition(conn, secret.version)
    return secret


async def test_neighbor_view_withholds_non_public_documents(
    database: Database, graph: Neo4jGraphStore, alpha_text: str, make_source: SourceFactory
) -> None:
    """LEX-001 second pass (adversarial): graph nodes, labels and edges of a non-public
    document written before the corpus became PUBLIC-only are withheld when read, without
    rebuilding the graph."""
    corpus = CorpusRepository(database)
    public = _accepted(make_source, alpha_text, _key())
    await corpus.store_accepted(public)
    secret = await _legacy_confidential(database, make_source)
    secret_id, public_id = secret.version.document_id, public.version.document_id
    resolve = {"gao:b-900010": secret_id}.get  # the public decision cites the secret one
    for doc in (public, secret):
        nodes, edges = decision_graph(doc.version, doc.citations, resolve, NOW)
        await graph.replace_document_graph(doc.version.document_id, nodes, edges)

    # The legacy data is in the graph ...
    assert await graph.neighbors(secret_id, Direction.OUT)
    raw = {
        p.paragraph_id: await graph.neighbors(p.paragraph_id, Direction.OUT)
        for p in public.version.paragraphs
    }
    citing = next(pid for pid, found in raw.items() if secret_id in {n.node.key for n in found})
    # ... but the read boundary withholds it.
    shown = await shared_neighbors(graph, corpus, citing, Direction.OUT)
    assert shown
    assert {n.node.key for n in shown} == {n.node.key for n in raw[citing]} - {secret_id}
    assert await shared_neighbors(graph, corpus, secret_id, Direction.OUT) == []
    secret_paragraph = secret.version.paragraphs[0].paragraph_id
    assert await shared_neighbors(graph, corpus, secret_paragraph, Direction.IN) == []
    assert await shared_neighbors(graph, corpus, "no-such-node", Direction.OUT) == []
    structure = await shared_neighbors(graph, corpus, public_id, Direction.OUT, limit=500)
    assert len(structure) == len(public.version.paragraphs)

    # An authority cited by both: only the public decision's paragraphs are shown.
    regulations = [n.node.key for n in raw[citing] if n.node.type is NodeType.REGULATION]
    assert regulations
    for key in regulations:
        citing_it = await shared_neighbors(graph, corpus, key, Direction.IN, limit=500)
        assert all(n.node.key.startswith(public.version.version_id) for n in citing_it)
    # Shared authority labels hold some citing document's text: shown by canonical key.
    assert all(n.node.label == n.node.key for n in shown if n.node.key in regulations)
    decisions = [n for n in structure if n.node.type is NodeType.DECISION]
    assert all(n.node.label == n.node.key for n in decisions)

    # Interpretive edges are judged by their evidence.
    issue = f"test-issue-{uuid.uuid4().hex[:12]}"
    issue_node = Node(
        key=issue,
        type=NodeType.LEGAL_ISSUE,
        label="Documentation of the evaluation",
        method=ExtractionMethod.MACHINE_EXTRACTED,
        review_status=ReviewStatus.UNREVIEWED,
    )
    mine, mine_edge = _holding(f"test-holding-{uuid.uuid4().hex[:12]}", issue, citing)
    theirs, theirs_edge = _holding(f"test-holding-{uuid.uuid4().hex[:12]}", issue, secret_paragraph)
    await graph.add_interpretive([issue_node, mine, theirs], [mine_edge, theirs_edge])
    assert len(await graph.neighbors(issue, Direction.IN)) == 2
    # Final review: interpretive nodes carry no document attribution of their own, so they
    # fail closed, whether queried directly or reached through public evidence.
    assert await shared_neighbors(graph, corpus, issue, Direction.IN) == []
    assert await shared_neighbors(graph, corpus, mine.key, Direction.OUT) == []
    assert len(await graph.neighbors(citing, Direction.OUT)) == len(raw[citing])

    # A malformed paragraph reference fails closed.
    await graph._driver.execute_query(
        "MATCH (d:Entity {key: $doc}) CREATE (d)-[:HAS_PARAGRAPH {edge_id: 'test-bad',"
        " method: 'deterministic', review_status: 'not_required', evidence_ids: [],"
        " created_at: $now}]->(:Entity:Paragraph {key: 'test-bad-paragraph', type: 'Paragraph',"
        " label: 'bad', method: 'deterministic', review_status: 'not_required'})",
        doc=public_id,
        now=NOW.isoformat(),
    )
    raw_structure = await graph.neighbors(public_id, Direction.OUT, limit=500)
    assert "test-bad-paragraph" in {n.node.key for n in raw_structure}
    structure = await shared_neighbors(graph, corpus, public_id, Direction.OUT, limit=500)
    assert "test-bad-paragraph" not in {n.node.key for n in structure}
    assert len(structure) == len(public.version.paragraphs)


async def test_withheld_neighbors_do_not_use_up_the_page(
    database: Database, graph: Neo4jGraphStore, alpha_text: str, make_source: SourceFactory
) -> None:
    """LEX-002 (audit: graph pagination): withheld neighbors that sort first used to fill
    the page, so the view showed nothing although disclosable neighbors existed."""
    corpus = CorpusRepository(database)
    public = _accepted(make_source, alpha_text, _key())
    await corpus.store_accepted(public)
    # "A-..." sorts before every "B-..." key, so its paragraphs come first in each page.
    secret = await _legacy_confidential(database, make_source, f"A-{uuid.uuid4().hex[:8]}")
    for doc in (public, secret):
        nodes, edges = decision_graph(doc.version, doc.citations, lambda _k: None, NOW)
        await graph.replace_document_graph(doc.version.document_id, nodes, edges)
    authority = "far:15.305(a)"  # cited by both decisions
    first = await graph.neighbors(authority, Direction.IN, [RelationType.CITES], limit=1)
    assert first[0].node.key.startswith(secret.version.version_id)
    shown = await shared_neighbors(graph, corpus, authority, Direction.IN, limit=1)
    assert len(shown) == 1
    assert not shown[0].node.key.startswith(secret.version.version_id)
