"""Corpus snapshots: the exact set of document versions that research runs against.

Activation and rollback are single transactions guarded by a table lock, so readers always
see exactly one active snapshot (or none) and never a partially switched state.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from lexgraph.common.errors import IntegrityError, LexGraphError
from lexgraph.persistence.database import Connection, Database


class SnapshotError(LexGraphError):
    """A snapshot operation was invalid (unknown versions, nothing to roll back to, ...)."""


@dataclass(frozen=True, slots=True)
class Snapshot:
    snapshot_id: int
    label: str
    is_active: bool


class SnapshotRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def create(self, label: str, version_ids: Sequence[str]) -> Snapshot:
        unique_ids = sorted(set(version_ids))
        if not unique_ids:
            raise SnapshotError("a snapshot must contain at least one version")
        async with self._db.transaction() as conn:
            found = await (
                await conn.execute(
                    "SELECT version_id FROM document_versions WHERE version_id = ANY(%s)",
                    (unique_ids,),
                )
            ).fetchall()
            missing = sorted(set(unique_ids) - {row["version_id"] for row in found})
            if missing:
                raise SnapshotError(f"unknown versions: {missing[:5]}")
            row = await (
                await conn.execute(
                    "INSERT INTO corpus_snapshots (label) VALUES (%s) RETURNING snapshot_id",
                    (label,),
                )
            ).fetchone()
            if row is None:  # pragma: no cover - INSERT ... RETURNING always yields a row
                raise IntegrityError("snapshot insert returned no row")
            snapshot_id = int(row["snapshot_id"])
            async with conn.cursor() as cursor:
                await cursor.executemany(
                    "INSERT INTO snapshot_versions (snapshot_id, version_id) VALUES (%s, %s)",
                    [(snapshot_id, version_id) for version_id in unique_ids],
                )
        return Snapshot(snapshot_id, label, is_active=False)

    async def activate(self, snapshot_id: int) -> Snapshot:
        async with self._db.transaction() as conn:
            return await _activate(conn, snapshot_id)

    async def rollback(self) -> Snapshot:
        """Re-activate the snapshot that was active before the most recent activation."""
        async with self._db.transaction() as conn:
            await conn.execute("LOCK TABLE corpus_snapshots IN EXCLUSIVE MODE")
            row = await (
                await conn.execute(
                    "SELECT previous_snapshot_id FROM snapshot_activations"
                    " ORDER BY activation_id DESC LIMIT 1"
                )
            ).fetchone()
            if row is None or row["previous_snapshot_id"] is None:
                raise SnapshotError("no previous snapshot to roll back to")
            return await _activate(conn, int(row["previous_snapshot_id"]))

    async def active(self) -> Snapshot | None:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT snapshot_id, label FROM corpus_snapshots WHERE is_active"
                )
            ).fetchone()
        return None if row is None else Snapshot(int(row["snapshot_id"]), row["label"], True)

    async def version_ids(self, snapshot_id: int) -> list[str]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT version_id FROM snapshot_versions WHERE snapshot_id = %s"
                    " ORDER BY version_id",
                    (snapshot_id,),
                )
            ).fetchall()
        return [row["version_id"] for row in rows]


async def _activate(conn: Connection, snapshot_id: int) -> Snapshot:
    await conn.execute("LOCK TABLE corpus_snapshots IN EXCLUSIVE MODE")
    target = await (
        await conn.execute(
            "SELECT snapshot_id, label, is_active FROM corpus_snapshots WHERE snapshot_id = %s",
            (snapshot_id,),
        )
    ).fetchone()
    if target is None:
        raise SnapshotError(f"unknown snapshot {snapshot_id}")
    if target["is_active"]:
        return Snapshot(snapshot_id, target["label"], True)
    current = await (
        await conn.execute("SELECT snapshot_id FROM corpus_snapshots WHERE is_active")
    ).fetchone()
    previous = None if current is None else int(current["snapshot_id"])
    await conn.execute("UPDATE corpus_snapshots SET is_active = false WHERE is_active")
    await conn.execute(
        "UPDATE corpus_snapshots SET is_active = true WHERE snapshot_id = %s", (snapshot_id,)
    )
    await conn.execute(
        "INSERT INTO snapshot_activations (snapshot_id, previous_snapshot_id) VALUES (%s, %s)",
        (snapshot_id, previous),
    )
    return Snapshot(snapshot_id, target["label"], True)
