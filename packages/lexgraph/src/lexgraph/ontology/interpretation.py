"""Interpretive ontology items: contracts, deterministic entity resolution, validation.

An *interpretation* is one interpretive relation (for example "the decision holds X", "the
protester argues Y", "the holding addresses issue Z"), validated against ``RELATIONS`` and
backed by verbatim quotations whose evidence ids point at exact source spans. Quotation
fidelity is checked by the caller (``verification``) before anything reaches this module;
here every rule that needs no source text is enforced.

Entity resolution is deterministic and conservative. A node's key is derived from its type,
its normalized label and, for document-specific nodes, the version it came from. An
interpretation's identity is (source, relation, target, party), *not* its evidence: the same
holding quoted from two paragraphs is one interpretation with two quotations, and the same
argument made by two parties is two interpretations (LEX-003 review).
Only ``LegalIssue`` nodes are shared across decisions, and only when their normalized labels
are identical. Nothing is fuzzy-matched: two differently worded issues stay two issues until
a human merges them.
"""

import re
import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.citations.extract import extract_citations
from lexgraph.citations.patterns import CitationKind
from lexgraph.common.hashing import sha256_json, sha256_text
from lexgraph.ontology.schema import (
    PARTY_RELATIONS,
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    NodeType,
    RelationType,
    ReviewStatus,
)

# Nodes the extractor may create, and the authority types it may only refer to.
EXTRACTABLE = frozenset(
    {
        NodeType.LEGAL_ISSUE,
        NodeType.HOLDING,
        NodeType.ARGUMENT,
        NodeType.MATERIAL_FACT,
        NodeType.CLAIM,
        NodeType.PROPOSITION,
        NodeType.OUTCOME,
        NodeType.REMEDY,
    }
)
_AUTHORITY_KINDS = {
    CitationKind.FAR: NodeType.REGULATION,
    CitationKind.DFARS: NodeType.REGULATION,
    CitationKind.CFR: NodeType.REGULATION,
    CitationKind.USC: NodeType.STATUTE,
}
_SPACE = re.compile(r"\s+")
_EDGE_PUNCT = " \t\n.,;:"


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_id: str = Field(min_length=1, max_length=300)
    quote: str = Field(min_length=1, max_length=4000)


class Interpretation(BaseModel):
    """A proposed interpretive relation, as an extractor or an attorney states it.

    ``source_label`` is None when the source is the decision itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    relation: RelationType
    source_type: NodeType
    source_label: str | None = Field(default=None, max_length=2000)
    target_type: NodeType
    target_label: str = Field(min_length=1, max_length=2000)
    party: str | None = Field(default=None, min_length=1, max_length=100)
    quotes: tuple[Quote, ...] = Field(min_length=1, max_length=5)


class SourceVersion(BaseModel):
    """The corpus version whose text evidences an interpretation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str
    document_id: str
    decision_date: date | None


class ExtractionProvenance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    method: ExtractionMethod
    run_id: uuid.UUID | None = None
    model_id: str | None = None
    prompt_version: str | None = None


class ResolvedNode(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    type: NodeType
    label: str
    version_id: str | None  # None: shared across decisions (LegalIssue) or an authority


class ResolvedInterpretation(BaseModel):
    """An interpretation with resolved keys and a validated edge, ready to store."""

    model_config = ConfigDict(frozen=True)

    edge: Edge
    nodes: tuple[ResolvedNode, ...]  # every node the edge needs, except the Decision
    quotes: tuple[Quote, ...]
    version: SourceVersion
    content_sha256: str

    @property
    def identity(self) -> str:
        """Stored id: who/what is related to what, by whom; independent of the evidence."""
        e = self.edge
        return sha256_json([e.source, e.relation.value, e.target, e.party])[:32]


class InterpretationError(ValueError):
    """The interpretation breaks an ontology rule; it is rejected, never repaired."""


def normalize_label(label: str) -> str:
    return _SPACE.sub(" ", label).strip(_EDGE_PUNCT).casefold()


def _node(node_type: NodeType, label: str, version: SourceVersion) -> ResolvedNode:
    if node_type in (NodeType.REGULATION, NodeType.STATUTE):
        found = [
            c.key
            for c in extract_citations(label)
            if c.key and _AUTHORITY_KINDS.get(c.kind) is node_type
        ]
        if len(found) != 1:
            raise InterpretationError(f"{node_type} must name exactly one {node_type} citation")
        return ResolvedNode(key=found[0], type=node_type, label=label.strip(), version_id=None)
    if node_type not in EXTRACTABLE:
        raise InterpretationError(f"{node_type} nodes cannot be created by interpretation")
    normalized = normalize_label(label)
    if not normalized:
        raise InterpretationError("a node needs a non-empty label")
    digest = sha256_text(f"{node_type.value}\n{normalized}")[:20]
    if node_type is NodeType.LEGAL_ISSUE:
        return ResolvedNode(
            key=f"issue:{digest}", type=node_type, label=label.strip(), version_id=None
        )
    key = f"{node_type.value.lower()}:{version.version_id}:{digest}"
    return ResolvedNode(key=key, type=node_type, label=label.strip(), version_id=version.version_id)


def resolve(
    item: Interpretation,
    version: SourceVersion,
    provenance: ExtractionProvenance,
    now: datetime,
) -> ResolvedInterpretation:
    """Resolve keys and validate the edge against the schema. Raises InterpretationError."""
    if provenance.method is ExtractionMethod.DETERMINISTIC:
        raise InterpretationError("interpretations are never deterministic")
    target = _node(item.target_type, item.target_label, version)
    nodes = [target]
    if item.source_type is NodeType.DECISION:
        if item.source_label is not None:
            raise InterpretationError("a decision source is the document itself; give no label")
        source_key = version.document_id
    else:
        if item.source_label is None:
            raise InterpretationError(f"a {item.source_type} source needs a label")
        source = _node(item.source_type, item.source_label, version)
        nodes.insert(0, source)
        source_key = source.key
    party = normalize_label(item.party) if item.party else None
    if item.relation in PARTY_RELATIONS and not party:
        raise InterpretationError(f"{item.relation} must name the party")
    for quote in item.quotes:
        if not quote.evidence_id.startswith(f"{version.version_id}#"):
            raise InterpretationError("evidence must come from the interpreted version")
    try:
        edge = Edge(
            source=source_key,
            source_type=item.source_type,
            relation=item.relation,
            target=target.key,
            target_type=target.type,
            party=party,
            provenance=EdgeProvenance(
                method=provenance.method,
                review_status=ReviewStatus.UNREVIEWED,
                evidence_ids=tuple(q.evidence_id for q in item.quotes),
                extraction_run_id=str(provenance.run_id) if provenance.run_id else None,
                model_id=provenance.model_id,
                prompt_version=provenance.prompt_version,
                created_at=now,
            ),
        )
    except ValueError as error:
        raise InterpretationError(str(error)) from error
    content = sha256_json(
        {
            "relation": [edge.source, edge.relation.value, edge.target],
            "party": party,
            "nodes": [[n.key, n.label] for n in nodes],
            "quotes": [q.model_dump() for q in item.quotes],
            "version_id": version.version_id,
        }
    )
    return ResolvedInterpretation(
        edge=edge, nodes=tuple(nodes), quotes=item.quotes, version=version, content_sha256=content
    )


def merge_quotes(first: Interpretation, second: Interpretation) -> Interpretation:
    """The same interpretation with the quotations of both (deduplicated, at most five)."""
    quotes = tuple(dict.fromkeys([*first.quotes, *second.quotes]))[:5]
    return first.model_copy(update={"quotes": quotes})
