"""Retrieval contracts shared by retrievers, the pipeline, and the research ledger.

Every passage is traceable to its immutable source: document id, version id (content
addressed), paragraph id and ordinal, and the paragraph's character offsets in the
version's original text. Surrounding paragraphs are returned as context, never as hits.
"""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.documents.model import ParagraphKind


class RetrievalMethod(StrEnum):
    CITATION = "citation"
    LEXICAL = "lexical"
    DENSE = "dense"
    GRAPH = "graph"
    CITED_AUTHORITY = "cited_authority"  # multi-hop: paragraphs of decisions the hits cite
    ONTOLOGY = "ontology"  # multi-hop: evidence of approved items sharing a legal issue
    RERANK = "rerank"


class MetadataFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tribunals: tuple[str, ...] = ()
    jurisdictions: tuple[str, ...] = ()
    document_types: tuple[str, ...] = ()
    decided_on_or_after: date | None = None
    decided_on_or_before: date | None = None
    paragraph_kinds: tuple[ParagraphKind, ...] = (ParagraphKind.BODY, ParagraphKind.FOOTNOTE)


class Hit(BaseModel):
    """One paragraph found by one method. ``rank`` is 1-based within that method."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paragraph_id: str
    method: RetrievalMethod
    rank: int = Field(ge=1)
    score: float


class ContextParagraph(BaseModel):
    """A paragraph next to a hit, returned for reading context only (not a retrieval hit)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paragraph_id: str
    ordinal: int
    kind: ParagraphKind
    start: int
    end: int
    text: str


class Passage(BaseModel):
    """A fused result with its source text loaded from the system of record.

    ``start``/``end`` are the paragraph's offsets in the version's original text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paragraph_id: str
    version_id: str
    document_id: str
    title: str
    decision_date: date | None
    kind: ParagraphKind
    text: str
    fused_score: float
    method_ranks: dict[RetrievalMethod, int]
    ordinal: int
    start: int
    end: int
    text_sha256: str
    tribunal: str
    jurisdiction: str
    document_type: str
    method_scores: dict[RetrievalMethod, float] = Field(default_factory=dict)
    duplicates: list[str] = Field(default_factory=list)  # same text, merged into this one
    context: list[ContextParagraph] = Field(default_factory=list)


class SearchCoverage(BaseModel):
    """What the search could see, for coverage statements. Counts are of PUBLIC versions
    in the snapshot (the only versions retrieval may return)."""

    model_config = ConfigDict(extra="forbid")

    snapshot_versions: int = 0
    eligible_versions: int = 0  # after metadata filters; searched via indexes, not read
    candidates: int = 0  # distinct paragraphs proposed by all methods
    returned_passages: int = 0  # after fusion, deduplication and the final cut
    returned_documents: int = 0
    filtered_hits_dropped: int = 0  # proposed by an index but outside the filters
    duplicates_merged: int = 0
    hops_run: int = 0
    graph_scan_limited: bool = False  # a graph scan stopped at its page limit


class RetrievalTrace(BaseModel):
    """What actually happened, for the research ledger. Failures are never hidden."""

    model_config = ConfigDict(extra="forbid")

    query: str
    methods_requested: list[RetrievalMethod]
    hits_per_method: dict[RetrievalMethod, int] = Field(default_factory=dict)
    failures: dict[RetrievalMethod, str] = Field(default_factory=dict)
    stale_hits_dropped: int = 0
    snapshot_id: int | None = None
    coverage: SearchCoverage = Field(default_factory=SearchCoverage)

    @property
    def degraded(self) -> bool:
        return bool(self.failures)
