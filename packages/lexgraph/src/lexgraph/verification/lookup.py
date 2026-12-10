"""PostgreSQL implementation of :class:`DecisionLookup`, restricted to one corpus snapshot
and to shared-corpus (PUBLIC) versions."""

from collections.abc import Mapping, Sequence

from lexgraph.persistence.corpus import SHARED_CORPUS_CLASSIFICATION
from lexgraph.persistence.database import Database
from lexgraph.verification.citations import DecisionRecord


class SnapshotDecisionLookup:
    def __init__(self, database: Database, snapshot_id: int) -> None:
        self._db = database
        self._snapshot_id = snapshot_id

    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT v.document_id, v.version_id, v.docket_numbers, v.decision_date,"
                    " v.title FROM document_versions v"
                    " JOIN snapshot_versions s ON s.version_id = v.version_id"
                    " WHERE s.snapshot_id = %s AND v.docket_numbers && %s::text[]"
                    " AND v.classification = %s ORDER BY v.version_id",
                    (self._snapshot_id, list(dockets), int(SHARED_CORPUS_CLASSIFICATION)),
                )
            ).fetchall()
        result: dict[str, list[DecisionRecord]] = {}
        for row in rows:
            record = DecisionRecord(
                document_id=row["document_id"],
                version_id=row["version_id"],
                docket_numbers=tuple(row["docket_numbers"]),
                decision_date=row["decision_date"],
                title=row["title"],
            )
            for docket in record.docket_numbers:
                if docket in dockets:
                    result.setdefault(docket, []).append(record)
        return result
