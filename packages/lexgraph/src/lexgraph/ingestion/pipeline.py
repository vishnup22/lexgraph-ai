"""Normalization stage of ingestion: policy gate, versioning, quality gate, citations.

Outcomes:
  * Rejected:    denied by data policy. No content is retained in the outcome, so blocked
                 material (e.g. export-controlled) cannot leak into storage or logs.
  * Quarantined: the source could not be versioned or failed a quality check. The outcome
                 keeps what is needed for human review.
  * Accepted:    an integrity-checked version, its quality report and its citations.
The stage is pure and deterministic: identical input always yields identical output.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lexgraph.common.errors import IntegrityError, InvalidIdentifierError
from lexgraph.documents.builder import SourceDocument, build_document_version
from lexgraph.documents.model import DocumentVersion
from lexgraph.documents.quality import (
    QualityReport,
    QualityThresholds,
    Severity,
    assess_quality,
)
from lexgraph.ingestion.citations import CitationOccurrence, extract_version_citations
from lexgraph.policy.classification import ClassificationPolicy, DataOperation


class QuarantineReason(StrEnum):
    INVALID_SOURCE = "invalid_source"
    QUALITY_FAILED = "quality_failed"


class NormalizationConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: ClassificationPolicy = Field(default_factory=ClassificationPolicy)
    thresholds: QualityThresholds = Field(default_factory=QualityThresholds)


class RejectedDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_system: str
    source_key: str
    reason: str


class QuarantinedDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_system: str
    source_key: str
    reason: QuarantineReason
    detail: str
    version: DocumentVersion | None = None
    quality: QualityReport | None = None


class AcceptedDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: DocumentVersion
    quality: QualityReport
    citations: tuple[CitationOccurrence, ...]


NormalizationOutcome = AcceptedDocument | QuarantinedDocument | RejectedDocument


def normalize_source(
    source: SourceDocument, config: NormalizationConfig | None = None
) -> NormalizationOutcome:
    settings = config or NormalizationConfig()
    system, key = source.provenance.source_system, source.source_key
    decision = settings.policy.evaluate(source.classification, DataOperation.INGEST)
    if not decision.allowed:
        return RejectedDocument(source_system=system, source_key=key, reason=decision.reason)
    try:
        version = build_document_version(source)
    except (InvalidIdentifierError, IntegrityError, ValidationError) as error:
        return QuarantinedDocument(
            source_system=system,
            source_key=key,
            reason=QuarantineReason.INVALID_SOURCE,
            detail=str(error),
        )
    report = assess_quality(version, settings.thresholds)
    if not report.passed:
        failed = sorted({f.check.value for f in report.findings if f.severity is Severity.ERROR})
        return QuarantinedDocument(
            source_system=system,
            source_key=key,
            reason=QuarantineReason.QUALITY_FAILED,
            detail="failed checks: " + ", ".join(failed),
            version=version,
            quality=report,
        )
    return AcceptedDocument(
        version=version, quality=report, citations=extract_version_citations(version)
    )
