"""Live Neo4j tests for the graph store (WP04)."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from lexgraph.documents.builder import SourceDocument
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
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

from .conftest import delete_test_nodes

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 8, tzinfo=UTC)
SourceFactory = Callable[..., SourceDocument]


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
