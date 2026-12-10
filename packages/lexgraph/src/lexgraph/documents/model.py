"""Document, version, paragraph and provenance records.

Invariants (checked by :meth:`DocumentVersion.verify_integrity`):
  * ``raw_text`` is the source text exactly as acquired; its SHA-256 is ``content_sha256``.
  * Every paragraph's ``text`` equals ``raw_text[start:end]`` and hashes to ``text_sha256``.
  * Paragraph ordinals are 1..n in document order and spans do not overlap.
Generated summaries and extracted relationships are never stored on these records.
"""

from bisect import bisect_right
from datetime import date, datetime
from enum import IntEnum, StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lexgraph.common.errors import IntegrityError
from lexgraph.common.hashing import sha256_text
from lexgraph.common.ids import make_paragraph_id, make_version_id


class DataClassification(IntEnum):
    """Ordered sensitivity levels. Higher values are more restricted."""

    PUBLIC = 0
    INTERNAL = 1
    CONFIDENTIAL = 2
    PRIVILEGED = 3
    EXPORT_CONTROLLED = 4


class ParagraphKind(StrEnum):
    HEADING = "heading"
    BODY = "body"
    FOOTNOTE = "footnote"


class Provenance(BaseModel):
    """Where a document version came from. Required for every stored version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_system: str
    source_url: str | None
    acquired_at: datetime
    acquisition_method: str = Field(description="e.g. 'bulk-download', 'api', 'fixture'")
    license: str = Field(description="SPDX id or explicit statement such as 'US-Gov-PD'")
    raw_sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="hash of acquired bytes")
    is_synthetic: bool = False


class Paragraph(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    paragraph_id: str
    ordinal: int = Field(ge=1)
    kind: ParagraphKind
    start: int = Field(ge=0)
    end: int
    text: str
    text_sha256: str
    footnote_number: int | None = None
    footnote_refs: tuple[int, ...] = ()


class DocumentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    tribunal: str
    jurisdiction: str
    document_type: str = Field(description="e.g. 'decision', 'regulation', 'brief'")
    decision_date: date | None = None
    docket_numbers: tuple[str, ...] = ()
    canonical_citation: str | None = None


class DocumentVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str
    version_id: str
    content_sha256: str
    raw_text: str
    metadata: DocumentMetadata
    provenance: Provenance
    classification: DataClassification
    paragraphs: tuple[Paragraph, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        self.verify_integrity()
        return self

    def verify_integrity(self) -> None:
        if sha256_text(self.raw_text) != self.content_sha256:
            raise IntegrityError(f"{self.version_id}: raw text hash mismatch")
        if make_version_id(self.document_id, self.content_sha256) != self.version_id:
            raise IntegrityError(f"{self.version_id}: version id does not match content hash")
        previous_end = 0
        for expected_ordinal, para in enumerate(self.paragraphs, start=1):
            if para.ordinal != expected_ordinal:
                raise IntegrityError(f"{para.paragraph_id}: ordinal out of sequence")
            if para.paragraph_id != make_paragraph_id(self.version_id, para.ordinal):
                raise IntegrityError(f"{para.paragraph_id}: id does not match version/ordinal")
            if para.start < previous_end or para.end <= para.start:
                raise IntegrityError(f"{para.paragraph_id}: overlapping or empty span")
            if self.raw_text[para.start : para.end] != para.text:
                raise IntegrityError(f"{para.paragraph_id}: text differs from raw source span")
            if sha256_text(para.text) != para.text_sha256:
                raise IntegrityError(f"{para.paragraph_id}: paragraph hash mismatch")
            previous_end = para.end

    def paragraph(self, ordinal: int) -> Paragraph:
        if not 1 <= ordinal <= len(self.paragraphs):
            raise KeyError(f"{self.version_id} has no paragraph {ordinal}")
        return self.paragraphs[ordinal - 1]

    def paragraph_at_offset(self, offset: int) -> Paragraph | None:
        """Return the paragraph containing a raw-text offset, or None if it falls between."""
        index = bisect_right(self.paragraphs, offset, key=lambda para: para.start) - 1
        if index >= 0 and offset < self.paragraphs[index].end:
            return self.paragraphs[index]
        return None
