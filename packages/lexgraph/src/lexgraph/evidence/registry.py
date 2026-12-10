"""Resolve evidence ids to exact source text and validate model-supplied references.

A reference is accepted only if it (1) parses, (2) resolves to a stored version, paragraph,
and in-bounds span, and (3) is within the evidence scope actually supplied to the caller
(an id, or a span inside a supplied paragraph). Rejected references are reported with a
reason; they are never repaired, guessed, or replaced.

This registry is in-memory; persistent storage arrives with WP03b.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from lexgraph.common.errors import (
    IntegrityError,
    InvalidIdentifierError,
    UnknownEvidenceError,
)
from lexgraph.common.ids import ParsedEvidenceId, parse_evidence_id
from lexgraph.documents.model import DocumentVersion, ParagraphKind


@dataclass(frozen=True, slots=True)
class EvidenceSpan:
    evidence_id: str
    document_id: str
    version_id: str
    paragraph_id: str
    paragraph_kind: ParagraphKind
    raw_start: int
    raw_end: int
    text: str


@dataclass(frozen=True, slots=True)
class RejectedReference:
    evidence_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class ReferenceCheck:
    accepted: tuple[EvidenceSpan, ...]
    rejected: tuple[RejectedReference, ...]

    @property
    def all_valid(self) -> bool:
        return not self.rejected


class EvidenceRegistry:
    def __init__(self) -> None:
        self._versions: dict[str, DocumentVersion] = {}

    def add(self, version: DocumentVersion) -> None:
        """Register a version. Re-adding an identical record is a no-op; a different record
        under an existing version id (changed metadata, classification or provenance) is a
        conflict that must be resolved explicitly, never silently ignored or overwritten."""
        existing = self._versions.get(version.version_id)
        if existing is None:
            self._versions[version.version_id] = version
        elif existing != version:
            raise IntegrityError(f"conflicting record for {version.version_id}")

    def resolve(self, evidence_id: str) -> EvidenceSpan:
        parsed = parse_evidence_id(evidence_id)
        version = self._versions.get(parsed.version_id)
        if version is None:
            raise UnknownEvidenceError(f"unknown document version in {evidence_id!r}")
        if parsed.ordinal > len(version.paragraphs):
            raise UnknownEvidenceError(f"paragraph does not exist: {evidence_id!r}")
        paragraph = version.paragraph(parsed.ordinal)
        start, end = _span(parsed, len(paragraph.text))
        return EvidenceSpan(
            evidence_id=evidence_id,
            document_id=parsed.document_id,
            version_id=parsed.version_id,
            paragraph_id=paragraph.paragraph_id,
            paragraph_kind=paragraph.kind,
            raw_start=paragraph.start + start,
            raw_end=paragraph.start + end,
            text=paragraph.text[start:end],
        )

    def check_references(
        self, evidence_ids: Iterable[str], supplied_scope: frozenset[str]
    ) -> ReferenceCheck:
        accepted: list[EvidenceSpan] = []
        rejected: list[RejectedReference] = []
        for evidence_id in evidence_ids:
            try:
                span = self.resolve(evidence_id)
            except (InvalidIdentifierError, UnknownEvidenceError) as error:
                rejected.append(RejectedReference(evidence_id, str(error)))
                continue
            if evidence_id in supplied_scope or span.paragraph_id in supplied_scope:
                accepted.append(span)
            else:
                rejected.append(RejectedReference(evidence_id, "not in supplied evidence scope"))
        return ReferenceCheck(accepted=tuple(accepted), rejected=tuple(rejected))


def _span(parsed: ParsedEvidenceId, paragraph_length: int) -> tuple[int, int]:
    if parsed.start is None or parsed.end is None:
        return 0, paragraph_length
    if parsed.end > paragraph_length:
        raise UnknownEvidenceError(
            f"span {parsed.start}-{parsed.end} exceeds paragraph length {paragraph_length}"
        )
    return parsed.start, parsed.end
