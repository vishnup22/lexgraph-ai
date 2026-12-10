"""Ingestion service: normalize and persist a batch of acquired sources.

Each source is processed in its own transaction, so one failure never rolls back or blocks
the others. Failures are recorded in the report with their error, never dropped. The
operation is idempotent: re-running a batch stores nothing new and reports
``already_present`` for every accepted source, which makes interrupted runs resumable.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field

import psycopg

from lexgraph.common.errors import LexGraphError
from lexgraph.documents.builder import SourceDocument
from lexgraph.ingestion.pipeline import (
    AcceptedDocument,
    NormalizationConfig,
    QuarantinedDocument,
    normalize_source,
)
from lexgraph.persistence.corpus import CorpusRepository, StoreStatus


@dataclass(frozen=True, slots=True)
class FailedSource:
    source_key: str
    error: str


@dataclass(slots=True)
class IngestReport:
    stored: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    duplicates: dict[str, tuple[str, ...]] = field(default_factory=dict)
    quarantined: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    failed: list[FailedSource] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """True when every source reached a recorded outcome (none failed)."""
        return not self.failed


async def ingest_sources(
    sources: Iterable[SourceDocument],
    repository: CorpusRepository,
    config: NormalizationConfig | None = None,
) -> IngestReport:
    report = IngestReport()
    for source in sources:
        try:
            await _ingest_one(source, repository, config, report)
        except (LexGraphError, psycopg.Error) as error:
            report.failed.append(
                FailedSource(source.source_key, f"{type(error).__name__}: {error}")
            )
    return report


async def _ingest_one(
    source: SourceDocument,
    repository: CorpusRepository,
    config: NormalizationConfig | None,
    report: IngestReport,
) -> None:
    outcome = normalize_source(source, config)
    if isinstance(outcome, AcceptedDocument):
        stored = await repository.store_accepted(outcome)
        target = report.stored if stored.status is StoreStatus.STORED else report.already_present
        target.append(stored.version_id)
        if stored.duplicate_of:
            report.duplicates[stored.version_id] = stored.duplicate_of
    elif isinstance(outcome, QuarantinedDocument):
        await repository.store_quarantine(source, outcome)
        report.quarantined.append(source.source_key)
    else:
        await repository.store_rejection(outcome)
        report.rejected.append(source.source_key)
