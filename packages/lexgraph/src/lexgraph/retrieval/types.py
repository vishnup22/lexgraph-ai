"""Retrieval contracts shared by retrievers, the pipeline, and the research ledger."""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.documents.model import ParagraphKind


class RetrievalMethod(StrEnum):
    CITATION = "citation"
    LEXICAL = "lexical"
    DENSE = "dense"
    GRAPH = "graph"
    RERANK = "rerank"


class MetadataFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tribunals: tuple[str, ...] = ()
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


class Passage(BaseModel):
    """A fused result with its source text loaded from the system of record."""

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


class RetrievalTrace(BaseModel):
    """What actually happened, for the research ledger. Failures are never hidden."""

    model_config = ConfigDict(extra="forbid")

    query: str
    methods_requested: list[RetrievalMethod]
    hits_per_method: dict[RetrievalMethod, int] = Field(default_factory=dict)
    failures: dict[RetrievalMethod, str] = Field(default_factory=dict)
    stale_hits_dropped: int = 0
    snapshot_id: int | None = None

    @property
    def degraded(self) -> bool:
        return bool(self.failures)
