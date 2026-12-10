"""Deterministic graph construction from a document version and its citations.

Produces Decision and Paragraph nodes, HAS_PARAGRAPH edges, and CITES edges whose evidence
is the exact citation span. A CITES edge records only that the text cites the authority,
never that the authority supports anything. Record citations and self-citations (a
decision's own caption, recognized by its docket numbers even when the resolver cannot map
it) are not authority citations and produce no edge.
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from lexgraph.citations.patterns import CitationKind
from lexgraph.common.ids import make_evidence_id
from lexgraph.documents.model import DocumentVersion
from lexgraph.ingestion.citations import CitationOccurrence
from lexgraph.ontology.schema import (
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    Node,
    NodeType,
    RelationType,
    ReviewStatus,
)

# Maps a GAO citation key (e.g. "gao:b-900010") to a corpus document id, or None.
DecisionResolver = Callable[[str], str | None]

_KIND_TO_NODE = {
    CitationKind.FAR: NodeType.REGULATION,
    CitationKind.DFARS: NodeType.REGULATION,
    CitationKind.CFR: NodeType.REGULATION,
    CitationKind.USC: NodeType.STATUTE,
    CitationKind.REPORTER: NodeType.UNRESOLVED_AUTHORITY,
}


def _structural(now: datetime, evidence: tuple[str, ...] = ()) -> EdgeProvenance:
    return EdgeProvenance(
        method=ExtractionMethod.DETERMINISTIC,
        review_status=ReviewStatus.NOT_REQUIRED,
        evidence_ids=evidence,
        created_at=now,
    )


def _node(key: str, node_type: NodeType, label: str) -> Node:
    return Node(
        key=key,
        type=node_type,
        label=label,
        method=ExtractionMethod.DETERMINISTIC,
        review_status=ReviewStatus.NOT_REQUIRED,
    )


def _target(
    occurrence: CitationOccurrence,
    occurrences: Sequence[CitationOccurrence],
    resolve: DecisionResolver,
) -> tuple[str, NodeType] | None:
    citation = occurrence.citation
    if citation.kind is CitationKind.ID:
        if citation.antecedent_index is None:
            return None
        citation = occurrences[citation.antecedent_index].citation
    if citation.key is None or citation.kind is CitationKind.RECORD:
        return None
    if citation.kind is CitationKind.GAO_DECISION:
        resolved = resolve(citation.key)
        return (
            (resolved, NodeType.DECISION)
            if resolved
            else (citation.key, NodeType.UNRESOLVED_AUTHORITY)
        )
    return citation.key, _KIND_TO_NODE[citation.kind]


def _citation_evidence(version: DocumentVersion, occurrence: CitationOccurrence) -> str:
    paragraph = next(p for p in version.paragraphs if p.paragraph_id == occurrence.paragraph_id)
    start = occurrence.citation.start - paragraph.start
    end = min(occurrence.citation.end, paragraph.end) - paragraph.start
    return make_evidence_id(paragraph.paragraph_id, start, end)


def decision_graph(
    version: DocumentVersion,
    occurrences: Sequence[CitationOccurrence],
    resolve: DecisionResolver,
    now: datetime,
) -> tuple[list[Node], list[Edge]]:
    decision = _node(version.document_id, NodeType.DECISION, version.metadata.title)
    nodes: dict[str, Node] = {decision.key: decision}
    own_keys = {version.document_id} | {f"gao:{d.lower()}" for d in version.metadata.docket_numbers}
    edges: list[Edge] = []
    for para in version.paragraphs:
        nodes[para.paragraph_id] = _node(para.paragraph_id, NodeType.PARAGRAPH, f"¶{para.ordinal}")
        edges.append(
            Edge(
                source=decision.key,
                source_type=NodeType.DECISION,
                relation=RelationType.HAS_PARAGRAPH,
                target=para.paragraph_id,
                target_type=NodeType.PARAGRAPH,
                provenance=_structural(now),
            )
        )
    for occurrence in occurrences:
        target = _target(occurrence, occurrences, resolve)
        if target is None or target[0] in own_keys:
            continue  # not an authority citation, or the decision's own caption
        key, node_type = target
        nodes.setdefault(key, _node(key, node_type, occurrence.citation.raw))
        evidence = (_citation_evidence(version, occurrence),)
        edges.append(
            Edge(
                source=occurrence.paragraph_id,
                source_type=NodeType.PARAGRAPH,
                relation=RelationType.CITES,
                target=key,
                target_type=node_type,
                provenance=_structural(now, evidence),
            )
        )
    return list(nodes.values()), edges
