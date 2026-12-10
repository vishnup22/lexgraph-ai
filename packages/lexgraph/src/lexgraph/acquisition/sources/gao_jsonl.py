"""Importer for the GAO bid protest corpus JSONL record format.

Record fields were verified during WP00 inspection of a third-party compilation of public
GAO decisions (PLAN.md §7). Mapping rules:

  * ``text`` becomes ``raw_text`` byte-for-byte; it is never cleaned or modified.
  * ``file_slug`` is the source key; ``b_numbers`` (comma-separated) become docket numbers.
  * ``url`` (the official gao.gov page) is the provenance URL.
  * Third-party labels (``outcome``, ``agency``, ``digest`` ...) are NOT imported: they are
    unverified, partly machine-derived, and not part of the authoritative text.
  * Invalid records are reported with their line number and never silently dropped.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lexgraph.citations.extract import parse_decision_date
from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification, DocumentMetadata, Provenance


class GaoRecord(BaseModel):
    """The subset of the record schema this importer relies on. Extra fields are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    url: str = Field(pattern=r"^https://www\.gao\.gov/")
    file_slug: str = Field(min_length=1)
    title: str = Field(min_length=1)
    b_numbers: str = Field(min_length=1)
    decision_date: str | None
    text: str = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class ImportSettings:
    source_system: str
    license: str
    dataset_sha256: str
    acquired_at: datetime


@dataclass(slots=True)
class ImportResult:
    sources: list[SourceDocument] = field(default_factory=list)
    invalid: dict[int, str] = field(default_factory=dict)


def _to_source(record: GaoRecord, line: str, settings: ImportSettings) -> SourceDocument:
    decision_date = parse_decision_date(record.decision_date) if record.decision_date else None
    if record.decision_date and decision_date is None:
        raise ValueError(f"unparseable decision_date {record.decision_date!r}")
    dockets = tuple(b.strip().upper() for b in record.b_numbers.split(",") if b.strip())
    return SourceDocument(
        source_key=record.file_slug,
        raw_text=record.text,
        metadata=DocumentMetadata(
            title=record.title,
            tribunal="GAO",
            jurisdiction="US-federal",
            document_type="bid_protest_decision",
            decision_date=decision_date,
            docket_numbers=dockets,
        ),
        provenance=Provenance(
            source_system=settings.source_system,
            source_url=record.url,
            acquired_at=settings.acquired_at,
            acquisition_method=f"jsonl-import:{settings.dataset_sha256[:16]}",
            license=settings.license,
            raw_sha256=sha256_text(line),
        ),
        classification=DataClassification.PUBLIC,
    )


def iter_records(lines: Iterator[str], settings: ImportSettings) -> ImportResult:
    result = ImportResult()
    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.rstrip("\n")
        if not line.strip():
            continue
        try:
            record = GaoRecord.model_validate(json.loads(line))
            result.sources.append(_to_source(record, line, settings))
        except (json.JSONDecodeError, ValidationError, ValueError) as error:
            result.invalid[number] = f"{type(error).__name__}: {str(error).splitlines()[0]}"
    return result
