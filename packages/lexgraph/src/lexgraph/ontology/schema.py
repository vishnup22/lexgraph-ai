"""Evidence-backed legal ontology: node types, relation specifications and edge validation.

The full specification, including future types, is ONTOLOGY.md. Principles enforced here:
  * Every edge carries provenance: extraction method, review status, and (where the relation
    requires it) evidence ids pointing at exact source spans.
  * Each relation declares which extraction methods may produce it. Structural facts (a
    decision has a paragraph, a paragraph cites an authority) are deterministic only;
    interpretive relations (holdings, arguments) are machine-extracted or human-authored
    and stay provisional until a human approves them.
  * A party's argument is a different relation from the tribunal's holding.
  * Authority status (binding, overruled, controlling) is deliberately NOT a relation type.
"""

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lexgraph.common.hashing import sha256_json
from lexgraph.common.ids import parse_evidence_id


class NodeType(StrEnum):
    DECISION = "Decision"
    REGULATION = "Regulation"
    STATUTE = "Statute"
    UNRESOLVED_AUTHORITY = "UnresolvedAuthority"
    PARAGRAPH = "Paragraph"
    LEGAL_ISSUE = "LegalIssue"
    HOLDING = "Holding"
    ARGUMENT = "Argument"
    MATERIAL_FACT = "MaterialFact"
    CLAIM = "Claim"  # a protest ground or claim a party raised
    PROPOSITION = "Proposition"  # a statement of law the tribunal stated
    OUTCOME = "Outcome"  # sustained, denied, dismissed, ... (as the decision states it)
    REMEDY = "Remedy"  # corrective action or relief the tribunal recommended or ordered


class RelationType(StrEnum):
    HAS_PARAGRAPH = "HAS_PARAGRAPH"
    CITES = "CITES"
    HAS_HOLDING = "HAS_HOLDING"
    ARGUES = "ARGUES"
    REJECTS_ARGUMENT = "REJECTS_ARGUMENT"
    ADDRESSES = "ADDRESSES"
    INTERPRETS = "INTERPRETS"
    HAS_MATERIAL_FACT = "HAS_MATERIAL_FACT"
    RAISES_CLAIM = "RAISES_CLAIM"
    RESOLVES = "RESOLVES"
    STATES_PROPOSITION = "STATES_PROPOSITION"
    HAS_OUTCOME = "HAS_OUTCOME"
    ORDERS_REMEDY = "ORDERS_REMEDY"


class ExtractionMethod(StrEnum):
    DETERMINISTIC = "deterministic"
    MACHINE_EXTRACTED = "machine_extracted"
    HUMAN_AUTHORED = "human_authored"


class ReviewStatus(StrEnum):
    NOT_REQUIRED = "not_required"  # deterministic structure, verified by integrity checks
    UNREVIEWED = "unreviewed"  # provisional: may not be presented as established
    APPROVED = "approved"
    REJECTED = "rejected"


class RelationSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    meaning: str
    sources: frozenset[NodeType]
    targets: frozenset[NodeType]
    methods: frozenset[ExtractionMethod]
    requires_evidence: bool


_AUTHORITIES = frozenset(
    {NodeType.DECISION, NodeType.REGULATION, NodeType.STATUTE, NodeType.UNRESOLVED_AUTHORITY}
)
_INTERPRETIVE = frozenset({ExtractionMethod.MACHINE_EXTRACTED, ExtractionMethod.HUMAN_AUTHORED})
_D, _P = NodeType.DECISION, NodeType.PARAGRAPH

RELATIONS: dict[RelationType, RelationSpec] = {
    RelationType.HAS_PARAGRAPH: RelationSpec(
        meaning="the decision's text contains this paragraph",
        sources=frozenset({_D}),
        targets=frozenset({_P}),
        methods=frozenset({ExtractionMethod.DETERMINISTIC}),
        requires_evidence=False,
    ),
    RelationType.CITES: RelationSpec(
        meaning="the paragraph contains a citation to the authority (not that it supports it)",
        sources=frozenset({_P}),
        targets=_AUTHORITIES,
        methods=frozenset({ExtractionMethod.DETERMINISTIC}),
        requires_evidence=True,
    ),
    RelationType.HAS_HOLDING: RelationSpec(
        meaning="the deciding tribunal adopted this holding",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.HOLDING}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.ARGUES: RelationSpec(
        meaning="a named party advanced this argument (not a finding of the tribunal)",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.ARGUMENT}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.REJECTS_ARGUMENT: RelationSpec(
        meaning="the holding rejects the party's argument",
        sources=frozenset({NodeType.HOLDING}),
        targets=frozenset({NodeType.ARGUMENT}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.ADDRESSES: RelationSpec(
        meaning="the holding or argument concerns the legal issue",
        sources=frozenset({NodeType.HOLDING, NodeType.ARGUMENT}),
        targets=frozenset({NodeType.LEGAL_ISSUE}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.INTERPRETS: RelationSpec(
        meaning="the holding construes the regulation or statute",
        sources=frozenset({NodeType.HOLDING}),
        targets=frozenset({NodeType.REGULATION, NodeType.STATUTE}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.HAS_MATERIAL_FACT: RelationSpec(
        meaning="the decision states this fact as found or undisputed",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.MATERIAL_FACT}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.RAISES_CLAIM: RelationSpec(
        meaning="a named party raised this claim or protest ground (not a finding)",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.CLAIM}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.RESOLVES: RelationSpec(
        meaning="the holding decides the claim",
        sources=frozenset({NodeType.HOLDING}),
        targets=frozenset({NodeType.CLAIM}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.STATES_PROPOSITION: RelationSpec(
        meaning="the tribunal states this proposition of law in its own voice",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.PROPOSITION}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.HAS_OUTCOME: RelationSpec(
        meaning="the decision's disposition, as the decision states it",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.OUTCOME}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
    RelationType.ORDERS_REMEDY: RelationSpec(
        meaning="the tribunal recommended or ordered this corrective action or relief",
        sources=frozenset({_D}),
        targets=frozenset({NodeType.REMEDY}),
        methods=_INTERPRETIVE,
        requires_evidence=True,
    ),
}

# Relations that record what a party said; they must name the party and are never findings.
PARTY_RELATIONS = frozenset({RelationType.ARGUES, RelationType.RAISES_CLAIM})


class Node(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(min_length=1, max_length=400)
    type: NodeType
    label: str = Field(max_length=2000)
    text: str | None = Field(default=None, max_length=20_000)
    method: ExtractionMethod
    review_status: ReviewStatus


class EdgeProvenance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    method: ExtractionMethod
    review_status: ReviewStatus
    evidence_ids: tuple[str, ...] = ()
    extraction_run_id: str | None = None
    model_id: str | None = None
    prompt_version: str | None = None
    created_at: datetime


class Edge(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    source_type: NodeType
    relation: RelationType
    target: str
    target_type: NodeType
    provenance: EdgeProvenance
    party: str | None = Field(default=None, description="for ARGUES: protester, agency, ...")

    @property
    def edge_id(self) -> str:
        return sha256_json(
            [self.source, self.relation.value, self.target, list(self.provenance.evidence_ids)]
        )[:32]

    @model_validator(mode="after")
    def _validate(self) -> Self:
        validate_edge(self)
        return self


def validate_edge(edge: Edge) -> None:
    """Raise ValueError if the edge violates its relation's specification."""
    spec = RELATIONS[edge.relation]
    if edge.source_type not in spec.sources or edge.target_type not in spec.targets:
        raise ValueError(f"{edge.relation} cannot connect {edge.source_type} to {edge.target_type}")
    if spec.requires_evidence and not edge.provenance.evidence_ids:
        raise ValueError(f"{edge.relation} requires evidence ids")
    if edge.relation in PARTY_RELATIONS and not edge.party:
        raise ValueError(f"{edge.relation} edges must name the party")
    if edge.relation not in PARTY_RELATIONS and edge.party:
        raise ValueError(f"{edge.relation} is not a party relation and cannot name a party")
    _validate_provenance(spec, edge.relation, edge.provenance)


def _validate_provenance(spec: RelationSpec, relation: RelationType, prov: EdgeProvenance) -> None:
    if prov.method not in spec.methods:
        raise ValueError(f"{relation} cannot be produced by {prov.method}")
    for evidence_id in prov.evidence_ids:
        parse_evidence_id(evidence_id)
    deterministic = prov.method is ExtractionMethod.DETERMINISTIC
    if deterministic != (prov.review_status is ReviewStatus.NOT_REQUIRED):
        raise ValueError(
            "deterministic edges are review status not_required; interpretive edges must be"
            " reviewed (they start as unreviewed)"
        )
    if prov.method is ExtractionMethod.MACHINE_EXTRACTED and not (
        prov.extraction_run_id and prov.model_id and prov.prompt_version
    ):
        raise ValueError("machine-extracted edges need run id, model id and prompt version")
