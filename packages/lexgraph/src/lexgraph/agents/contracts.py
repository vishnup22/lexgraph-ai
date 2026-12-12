"""Typed output contracts for every agent. Model output that does not validate is rejected
by the gateway; it is never coerced or repaired here."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.ontology.schema import NodeType, RelationType
from lexgraph.verification.support import SupportingQuote

_Text = Field(min_length=1, max_length=2000)


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ResearchPlan(_Contract):
    issues: list[str] = Field(min_length=1, max_length=8)
    queries: list[str] = Field(min_length=1, max_length=8)


class AssertionKind(StrEnum):
    HOLDING = "holding"  # what a tribunal decided
    RULE = "rule"  # a statement of the governing legal standard
    FACT = "fact"  # a fact found or stated in a decision
    ARGUMENT = "argument"  # a position advanced by a party
    PROCEDURAL = "procedural"


class DraftAssertion(_Contract):
    text: str = _Text
    kind: AssertionKind
    support: list[SupportingQuote] = Field(min_length=1, max_length=6)


class DraftFindings(_Contract):
    assertions: list[DraftAssertion] = Field(max_length=20)
    unanswered: list[str] = Field(default_factory=list, max_length=10)


class Verdict(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    NOT_SUPPORTED = "not_supported"
    CONTRADICTED = "contradicted"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class VerifierJudgment(_Contract):
    verdict: Verdict
    quotes: list[SupportingQuote] = Field(default_factory=list, max_length=6)
    rationale: str = Field(min_length=1, max_length=1500)


class CounterKind(StrEnum):
    ADVERSE_AUTHORITY = "adverse_authority"
    DISTINGUISHING_FACTS = "distinguishing_facts"
    FACTUAL_GAP = "factual_gap"
    PROCEDURAL = "procedural"


class Counterargument(_Contract):
    argument: str = _Text
    kind: CounterKind
    support: list[SupportingQuote] = Field(min_length=1, max_length=6)


class OpposingAnalysis(_Contract):
    counterarguments: list[Counterargument] = Field(max_length=10)
    unsupported_concerns: list[str] = Field(default_factory=list, max_length=10)


class ExtractedAssertion(_Contract):
    text: str = _Text
    kind: AssertionKind
    location_evidence_id: str = Field(min_length=1, max_length=300)
    cited_authorities: list[str] = Field(default_factory=list, max_length=10)


class ExtractedAssertions(_Contract):
    assertions: list[ExtractedAssertion] = Field(max_length=30)


class ProposedRelation(_Contract):
    """One interpretive relation proposed by the ontology extractor (provisional)."""

    relation: RelationType
    source_type: NodeType
    source_label: str | None = Field(default=None, max_length=2000)
    target_type: NodeType
    target_label: str = _Text
    party: str | None = Field(default=None, min_length=1, max_length=100)
    support: list[SupportingQuote] = Field(min_length=1, max_length=3)


class OntologyExtraction(_Contract):
    relations: list[ProposedRelation] = Field(max_length=40)
