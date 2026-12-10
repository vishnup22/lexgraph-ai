"""Corpus repository: stores normalization outcomes and loads verified document versions.

* Storing an accepted document is idempotent: re-storing the same version only records the
  new acquisition. A different text under an existing version id raises IntegrityError.
* Exact duplicates (same text under another document id) are recorded, not hidden.
* Loading a version re-runs every integrity check, so corrupted rows can never be served.
* The corpus is shared by every tenant, so it holds and serves PUBLIC material only
  (``SHARED_CORPUS_CLASSIFICATION``) until tenant-aware access to confidential corpus
  material exists. Storing anything else is refused; reads never return anything else, even
  rows written before this rule (they are treated as absent).
"""

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from psycopg.types.json import Jsonb

from lexgraph.common.errors import IntegrityError, PolicyViolationError
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import (
    DataClassification,
    DocumentMetadata,
    DocumentVersion,
    Paragraph,
    ParagraphKind,
    Provenance,
)
from lexgraph.ingestion.pipeline import AcceptedDocument, QuarantinedDocument, RejectedDocument
from lexgraph.persistence.database import Connection, Database


class StoreStatus(StrEnum):
    STORED = "stored"
    ALREADY_PRESENT = "already_present"


@dataclass(frozen=True, slots=True)
class StoreOutcome:
    version_id: str
    status: StoreStatus
    duplicate_of: tuple[str, ...]


SHARED_CORPUS_CLASSIFICATION = DataClassification.PUBLIC
# Each document's most recently stored version (a filter on document_id is pushed down).
_LATEST = (
    "(SELECT DISTINCT ON (document_id) document_id, version_id, classification"
    " FROM document_versions ORDER BY document_id, created_at DESC, version_id)"
)
_VERSION_COLUMNS = (
    "version_id, document_id, content_sha256, raw_text, classification, title, tribunal,"
    " jurisdiction, document_type, decision_date, docket_numbers, canonical_citation"
)


class CorpusRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def store_accepted(self, accepted: AcceptedDocument) -> StoreOutcome:
        version = accepted.version
        if version.classification is not SHARED_CORPUS_CLASSIFICATION:
            raise PolicyViolationError(
                f"the shared corpus accepts {SHARED_CORPUS_CLASSIFICATION.name} documents only"
                f" ({version.classification.name} refused)"
            )
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO source_documents (document_id, source_system, source_key)"
                " VALUES (%s, %s, %s) ON CONFLICT (document_id) DO NOTHING",
                (
                    version.document_id,
                    version.provenance.source_system,
                    version.document_id.split(":", 1)[1],
                ),
            )
            row = await (
                await conn.execute(
                    "SELECT content_sha256 FROM document_versions WHERE version_id = %s FOR UPDATE",
                    (version.version_id,),
                )
            ).fetchone()
            if row is None:
                await _insert_version(conn, accepted)
                status = StoreStatus.STORED
            elif row["content_sha256"] != version.content_sha256:
                raise IntegrityError(f"hash collision on version id {version.version_id}")
            else:
                status = StoreStatus.ALREADY_PRESENT
            await _insert_acquisition(conn, version)
            duplicates = await _record_duplicates(conn, version)
        return StoreOutcome(version.version_id, status, duplicates)

    async def store_quarantine(self, source: SourceDocument, outcome: QuarantinedDocument) -> None:
        findings = outcome.quality.model_dump(mode="json")["findings"] if outcome.quality else None
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO quarantine (source_system, source_key, reason, detail, raw_sha256,"
                " raw_text, findings) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (source_system, source_key, raw_sha256) DO NOTHING",
                (
                    outcome.source_system,
                    outcome.source_key,
                    outcome.reason.value,
                    outcome.detail,
                    source.provenance.raw_sha256,
                    source.raw_text,
                    Jsonb(findings) if findings is not None else None,
                ),
            )

    async def store_rejection(self, outcome: RejectedDocument) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO ingestion_rejections (source_system, source_key, reason)"
                " VALUES (%s, %s, %s)",
                (outcome.source_system, outcome.source_key, outcome.reason),
            )

    async def load_version(self, version_id: str) -> DocumentVersion | None:
        versions = await self.load_versions([version_id])
        return versions[0] if versions else None

    async def load_versions(self, version_ids: Sequence[str]) -> list[DocumentVersion]:
        """Load and integrity-check versions; unknown or non-public ids are omitted (callers
        compare)."""
        if not version_ids:
            return []
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    f"SELECT {_VERSION_COLUMNS} FROM document_versions"  # noqa: S608 - constant
                    " WHERE version_id = ANY(%s) AND classification = %s ORDER BY version_id",
                    (list(version_ids), int(SHARED_CORPUS_CLASSIFICATION)),
                )
            ).fetchall()
            found = [row["version_id"] for row in rows]
            paragraphs = await (
                await conn.execute(
                    "SELECT * FROM paragraphs WHERE version_id = ANY(%s)"
                    " ORDER BY version_id, ordinal",
                    (found,),
                )
            ).fetchall()
            acquisitions = await (
                await conn.execute(
                    "SELECT DISTINCT ON (version_id) * FROM acquisitions"
                    " WHERE version_id = ANY(%s) ORDER BY version_id, acquired_at, acquisition_id",
                    (found,),
                )
            ).fetchall()
        by_version: dict[str, list[Paragraph]] = {}
        for para in paragraphs:
            by_version.setdefault(para["version_id"], []).append(_paragraph(para))
        provenance = {a["version_id"]: _provenance(a) for a in acquisitions}
        return [
            _version(
                row, tuple(by_version.get(row["version_id"], [])), provenance[row["version_id"]]
            )
            for row in rows
        ]

    async def latest_version_ids(self) -> list[str]:
        """The most recently stored version of every document (input to a new snapshot)."""
        async with self._db.transaction() as connection:
            rows = await (
                await connection.execute(
                    f"SELECT version_id FROM {_LATEST} latest"  # noqa: S608 - constant
                    " WHERE classification = %s ORDER BY version_id",
                    (int(SHARED_CORPUS_CLASSIFICATION),),
                )
            ).fetchall()
        return [row["version_id"] for row in rows]

    async def shared_references(
        self, version_ids: Collection[str], document_ids: Collection[str]
    ) -> set[str]:
        """The given ids that the shared corpus may disclose: PUBLIC versions, and documents
        whose latest version is PUBLIC. Unknown and non-public ids are omitted."""
        if not version_ids and not document_ids:
            return set()
        async with self._db.transaction() as connection:
            rows = await (
                await connection.execute(
                    "SELECT version_id AS id FROM document_versions"  # noqa: S608 - constant
                    " WHERE version_id = ANY(%s) AND classification = %s"
                    f" UNION SELECT document_id FROM {_LATEST} latest"
                    " WHERE document_id = ANY(%s) AND classification = %s",
                    (
                        list(version_ids),
                        int(SHARED_CORPUS_CLASSIFICATION),
                        list(document_ids),
                        int(SHARED_CORPUS_CLASSIFICATION),
                    ),
                )
            ).fetchall()
        return {row["id"] for row in rows}

    async def versions_for_docket(self, docket_number: str) -> list[str]:
        """Version ids whose docket numbers include ``docket_number`` (case-insensitive)."""
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT version_id FROM document_versions"
                    " WHERE upper(%s) = ANY(docket_numbers) AND classification = %s"
                    " ORDER BY version_id",
                    (docket_number, int(SHARED_CORPUS_CLASSIFICATION)),
                )
            ).fetchall()
        return [row["version_id"] for row in rows]


async def _insert_version(conn: Connection, accepted: AcceptedDocument) -> None:
    version, meta = accepted.version, accepted.version.metadata
    await conn.execute(
        f"INSERT INTO document_versions ({_VERSION_COLUMNS})"  # noqa: S608 - constant columns
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            version.version_id,
            version.document_id,
            version.content_sha256,
            version.raw_text,
            int(version.classification),
            meta.title,
            meta.tribunal,
            meta.jurisdiction,
            meta.document_type,
            meta.decision_date,
            [d.upper() for d in meta.docket_numbers],
            meta.canonical_citation,
        ),
    )
    async with conn.cursor() as cursor:
        await cursor.executemany(
            "INSERT INTO paragraphs (paragraph_id, version_id, ordinal, kind, start_offset,"
            " end_offset, text, text_sha256, footnote_number, footnote_refs)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    p.paragraph_id,
                    version.version_id,
                    p.ordinal,
                    p.kind.value,
                    p.start,
                    p.end,
                    p.text,
                    p.text_sha256,
                    p.footnote_number,
                    list(p.footnote_refs),
                )
                for p in version.paragraphs
            ],
        )
        await cursor.executemany(
            "INSERT INTO citations (version_id, ordinal, paragraph_id, kind, citation_key, raw,"
            " start_offset, end_offset, pinpoint, b_numbers, decision_date, cpd, year,"
            " antecedent_ordinal, warnings)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    version.version_id,
                    index,
                    o.paragraph_id,
                    o.citation.kind.value,
                    o.citation.key,
                    o.citation.raw,
                    o.citation.start,
                    o.citation.end,
                    o.citation.pinpoint,
                    list(o.citation.b_numbers),
                    o.citation.decision_date,
                    o.citation.cpd,
                    o.citation.year,
                    o.citation.antecedent_index,
                    list(o.citation.warnings),
                )
                for index, o in enumerate(accepted.citations)
            ],
        )
    await conn.execute(
        "INSERT INTO quality_reports (version_id, passed, findings) VALUES (%s, %s, %s)",
        (
            version.version_id,
            accepted.quality.passed,
            Jsonb(json.loads(accepted.quality.model_dump_json())["findings"]),
        ),
    )


async def _insert_acquisition(conn: Connection, version: DocumentVersion) -> None:
    p = version.provenance
    await conn.execute(
        "INSERT INTO acquisitions (version_id, source_system, source_url, acquired_at,"
        " acquisition_method, license, raw_sha256, is_synthetic)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (version_id, raw_sha256, acquired_at) DO NOTHING",
        (
            version.version_id,
            p.source_system,
            p.source_url,
            p.acquired_at,
            p.acquisition_method,
            p.license,
            p.raw_sha256,
            p.is_synthetic,
        ),
    )


async def _record_duplicates(conn: Connection, version: DocumentVersion) -> tuple[str, ...]:
    rows = await (
        await conn.execute(
            "SELECT version_id FROM document_versions"
            " WHERE content_sha256 = %s AND document_id <> %s ORDER BY version_id",
            (version.content_sha256, version.document_id),
        )
    ).fetchall()
    duplicates = tuple(row["version_id"] for row in rows)
    for other in duplicates:
        await conn.execute(
            "INSERT INTO content_duplicates (version_id, duplicate_version_id) VALUES (%s, %s)"
            " ON CONFLICT DO NOTHING",
            (version.version_id, other),
        )
    return duplicates


def _paragraph(row: dict[str, object]) -> Paragraph:
    return Paragraph.model_validate(
        {
            "paragraph_id": row["paragraph_id"],
            "ordinal": row["ordinal"],
            "kind": ParagraphKind(str(row["kind"])),
            "start": row["start_offset"],
            "end": row["end_offset"],
            "text": row["text"],
            "text_sha256": row["text_sha256"],
            "footnote_number": row["footnote_number"],
            "footnote_refs": row["footnote_refs"],
        }
    )


def _provenance(row: dict[str, object]) -> Provenance:
    return Provenance.model_validate(
        {
            "source_system": row["source_system"],
            "source_url": row["source_url"],
            "acquired_at": row["acquired_at"],
            "acquisition_method": row["acquisition_method"],
            "license": row["license"],
            "raw_sha256": row["raw_sha256"],
            "is_synthetic": row["is_synthetic"],
        }
    )


def _version(
    row: dict[str, object], paragraphs: tuple[Paragraph, ...], provenance: Provenance
) -> DocumentVersion:
    metadata = DocumentMetadata.model_validate(
        {
            "title": row["title"],
            "tribunal": row["tribunal"],
            "jurisdiction": row["jurisdiction"],
            "document_type": row["document_type"],
            "decision_date": row["decision_date"],
            "docket_numbers": row["docket_numbers"],
            "canonical_citation": row["canonical_citation"],
        }
    )
    return DocumentVersion(
        document_id=str(row["document_id"]),
        version_id=str(row["version_id"]),
        content_sha256=str(row["content_sha256"]),
        raw_text=str(row["raw_text"]),
        metadata=metadata,
        provenance=provenance,
        classification=DataClassification(int(str(row["classification"]))),
        paragraphs=paragraphs,
    )
