"""Build a verified :class:`DocumentVersion` from an acquired source document."""

from pydantic import BaseModel, ConfigDict

from lexgraph.common.hashing import sha256_text
from lexgraph.common.ids import make_document_id, make_version_id
from lexgraph.documents.model import (
    DataClassification,
    DocumentMetadata,
    DocumentVersion,
    Provenance,
)
from lexgraph.documents.segmentation import segment_paragraphs


class SourceDocument(BaseModel):
    """Acquired text plus everything needed to version it. Input contract for ingestion."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_key: str
    raw_text: str
    metadata: DocumentMetadata
    provenance: Provenance
    classification: DataClassification


def build_document_version(source: SourceDocument) -> DocumentVersion:
    """Segment and integrity-check a version. The source system comes from the provenance."""
    document_id = make_document_id(source.provenance.source_system, source.source_key)
    content_sha256 = sha256_text(source.raw_text)
    version_id = make_version_id(document_id, content_sha256)
    return DocumentVersion(
        document_id=document_id,
        version_id=version_id,
        content_sha256=content_sha256,
        raw_text=source.raw_text,
        metadata=source.metadata,
        provenance=source.provenance,
        classification=source.classification,
        paragraphs=segment_paragraphs(version_id, source.raw_text),
    )
