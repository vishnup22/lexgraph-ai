"""PostgreSQL store for matter context items (LEX-004, ADR-0008).

Every read and write is scoped to the actor's tenant and requires membership of the matter.
Every change locks the matter row, increments its context version and appends one event per
changed item, so the context at any version is reproducible. Withdrawing an item (reject or
supersede) makes its dependants stale and invalidates the approvals of every run that was
shown any of them, in the same transaction.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from lexgraph.common.errors import ApprovalError, AuthorizationError, LexGraphError
from lexgraph.context.assembler import contradicts
from lexgraph.context.model import (
    ContextItem,
    ContextKind,
    Decision,
    ItemStatus,
    NewItem,
)
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit
from lexgraph.workflows.approvals import invalidate_approvals

MAX_ITEMS_PER_MATTER = 5000
_OPEN = (ItemStatus.PROPOSED, ItemStatus.APPROVED)

_ITEM = (
    "SELECT i.*, ARRAY(SELECT d.depends_on FROM context_dependencies d"
    "  WHERE d.item_id = i.item_id ORDER BY d.depends_on) AS depends_on"
    " FROM context_items i"
)
# The status of each item as of a version, from the event history.
_AT_VERSION = (
    "SELECT i.*, e.status AS status_at, e.version AS version_at,"
    " ARRAY(SELECT d.depends_on FROM context_dependencies d"
    "  WHERE d.item_id = i.item_id ORDER BY d.depends_on) AS depends_on"
    " FROM context_items i"
    " JOIN LATERAL (SELECT ev.status, ev.version FROM context_events ev"
    "  WHERE ev.item_id = i.item_id AND ev.version <= %s"
    "  ORDER BY ev.version DESC LIMIT 1) e ON true"
    " WHERE i.tenant_id = %s AND i.matter_id = %s ORDER BY i.created_at, i.item_id"
)


_VERSION = "SELECT context_version FROM matters WHERE matter_id = %s AND tenant_id = %s"
_LOCKED_VERSION = _VERSION + " FOR SHARE"


class ContextError(LexGraphError, ValueError):
    """A context change that the item's state or the matter does not allow (invalid input)."""


class MatterContextStore:
    def __init__(self, database: Database, security: SecurityRepository) -> None:
        self._db = database
        self._security = security

    async def add_item(self, actor: Actor, matter_id: uuid.UUID, item: NewItem) -> ContextItem:
        """Propose an item. It is not shown to any model until an attorney approves it."""
        await self._security.require_matter(actor, matter_id, Permission.RUN_WORKFLOW)
        item_id = uuid.uuid4()
        async with self._db.transaction() as conn:
            version = await _next_version(conn, actor.tenant_id, matter_id)
            await _check_references(conn, actor.tenant_id, matter_id, item)
            await conn.execute(
                "INSERT INTO context_items (item_id, tenant_id, matter_id, kind, subject, text,"
                " evidence_ids, source, source_run_id, supersedes, content_sha256, created_by,"
                " status, status_version)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'proposed', %s)",
                (
                    item_id,
                    actor.tenant_id,
                    matter_id,
                    item.kind,
                    item.subject,
                    item.text,
                    list(item.evidence_ids),
                    item.source,
                    item.source_run_id,
                    item.supersedes,
                    item.content_sha256(matter_id),
                    actor.user_id,
                    version,
                ),
            )
            for target in item.depends_on:
                await conn.execute(
                    "INSERT INTO context_dependencies (item_id, depends_on) VALUES (%s, %s)",
                    (item_id, target),
                )
            await _event(
                conn, matter_id, version, {item_id: ItemStatus.PROPOSED}, (actor, None, None)
            )
            await audit(conn, actor, "context.propose", str(item_id), {"version": version})
        return await self._get(actor.tenant_id, item_id)

    async def decide(self, actor: Actor, item_id: uuid.UUID, decision: Decision) -> ContextItem:
        """An attorney approves or rejects a proposed item, or withdraws an approved one."""
        actor.require(Permission.APPROVE_OUTPUT)
        current = await self._get(actor.tenant_id, item_id)
        await self._security.require_matter(actor, current.matter_id, Permission.APPROVE_OUTPUT)
        async with self._db.transaction() as conn:
            version = await _next_version(conn, actor.tenant_id, current.matter_id)
            row = await (
                await conn.execute(
                    "SELECT status, content_sha256, supersedes FROM context_items"
                    " WHERE item_id = %s FOR UPDATE",
                    (item_id,),
                )
            ).fetchone()
            if row is None:  # pragma: no cover - read above in this tenant; never deleted
                raise AuthorizationError("context item not found")
            status = _transition(ItemStatus(row["status"]), decision.approve)
            if row["content_sha256"] != decision.subject_sha256:
                raise ApprovalError("the item changed since it was shown; review it again")
            await conn.execute(
                "UPDATE context_items SET status = %s, status_version = %s, decided_by = %s,"
                " decided_at = now(), note = %s WHERE item_id = %s",
                (status, version, actor.user_id, decision.note, item_id),
            )
            changed: dict[uuid.UUID, ItemStatus] = {item_id: status}
            withdrawn = [item_id] if status is ItemStatus.REJECTED else []
            if status is ItemStatus.APPROVED and row["supersedes"] is not None:
                replaced = await _supersede(conn, row["supersedes"], version)
                changed.update(dict.fromkeys(replaced, ItemStatus.SUPERSEDED))
                withdrawn.extend(replaced)
            stale = await _mark_stale(conn, withdrawn, version)
            changed.update(dict.fromkeys(stale, ItemStatus.STALE))
            await _event(conn, current.matter_id, version, changed, (actor, item_id, decision.note))
            # An approval can also change what other items mean: a correction (or a differing
            # item on the same subject) withholds them from later contexts, so runs shown them
            # lose their approvals too.
            affected = [*withdrawn, *stale]
            if status is ItemStatus.APPROVED:
                affected.extend(await _contradicted(conn, current))
            gates = await invalidate_approvals(conn, await _runs_shown(conn, affected))
            detail = {"version": version, "changed": len(changed), "gates_invalidated": gates}
            await audit(conn, actor, f"context.{status.value}", str(item_id), detail)
        return await self._get(actor.tenant_id, item_id)

    async def items(
        self, actor: Actor, matter_id: uuid.UUID, at_version: int | None = None
    ) -> tuple[int, list[ContextItem]]:
        """Every item of the matter with its status now, or as it was at ``at_version``."""
        await self._security.require_matter(actor, matter_id, Permission.VIEW_MATTER)
        async with self._db.transaction() as conn:
            current = await _version(conn, actor.tenant_id, matter_id, lock=False)
            version = current if at_version is None else min(at_version, current)
            rows = await (
                await conn.execute(_AT_VERSION, (version, actor.tenant_id, matter_id))
            ).fetchall()
        items = [
            _item({**r, "status": r["status_at"], "status_version": r["version_at"]}) for r in rows
        ]
        return version, items

    async def _get(self, tenant_id: str, item_id: uuid.UUID) -> ContextItem:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    _ITEM + " WHERE i.item_id = %s AND i.tenant_id = %s", (item_id, tenant_id)
                )
            ).fetchone()
        if row is None:
            raise AuthorizationError("context item not found")
        return _item(row)


async def load_approved(
    database: Database, tenant_id: str, matter_id: uuid.UUID, run_id: uuid.UUID | None
) -> tuple[int, list[ContextItem]]:
    """The approved items and the version they belong to, for a workflow step of ``run_id``
    (which revalidates its authorization immediately before). In the same transaction, the
    run is recorded as a user of every item read, so that no change can slip between the
    read and the record: any later change to one of them invalidates the run's approvals."""
    async with database.transaction() as conn:
        version = await _version(conn, tenant_id, matter_id, lock=True)
        rows = await (
            await conn.execute(
                _ITEM + " WHERE i.tenant_id = %s AND i.matter_id = %s AND i.status = 'approved'"
                " ORDER BY i.created_at, i.item_id",
                (tenant_id, matter_id),
            )
        ).fetchall()
        for row in rows if run_id is not None else []:  # None: a read outside any run
            await conn.execute(
                "INSERT INTO run_context_items (run_id, item_id) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                (run_id, row["item_id"]),
            )
    return version, [_item(r) for r in rows]


def _transition(status: ItemStatus, approve: bool) -> ItemStatus:
    if status is ItemStatus.PROPOSED:
        return ItemStatus.APPROVED if approve else ItemStatus.REJECTED
    if status is ItemStatus.APPROVED and not approve:
        return ItemStatus.REJECTED  # withdrawal of an earlier approval
    raise ApprovalError(f"the item is {status.value}; propose a new item instead")


async def _version(conn: Connection, tenant_id: str, matter_id: uuid.UUID, *, lock: bool) -> int:
    row = await (
        await conn.execute(
            _LOCKED_VERSION if lock else _VERSION,
            (matter_id, tenant_id),
        )
    ).fetchone()
    if row is None:
        raise AuthorizationError("matter not found")
    return int(row["context_version"])


async def _next_version(conn: Connection, tenant_id: str, matter_id: uuid.UUID) -> int:
    """Lock the matter's context and claim its next version (serializes all changes)."""
    row = await (
        await conn.execute(
            "UPDATE matters SET context_version = context_version + 1"
            " WHERE matter_id = %s AND tenant_id = %s RETURNING context_version",
            (matter_id, tenant_id),
        )
    ).fetchone()
    if row is None:
        raise AuthorizationError("matter not found")
    return int(row["context_version"])


async def _check_references(
    conn: Connection, tenant_id: str, matter_id: uuid.UUID, item: NewItem
) -> None:
    count = await (
        await conn.execute(
            "SELECT count(*) AS n FROM context_items WHERE matter_id = %s", (matter_id,)
        )
    ).fetchone()
    if count is not None and count["n"] >= MAX_ITEMS_PER_MATTER:
        raise ContextError(f"a matter holds at most {MAX_ITEMS_PER_MATTER} context items")
    referenced = [*item.depends_on, *([item.supersedes] if item.supersedes else [])]
    rows = await (
        await conn.execute(
            "SELECT item_id, kind, status FROM context_items"
            " WHERE item_id = ANY(%s) AND tenant_id = %s AND matter_id = %s",
            (referenced, tenant_id, matter_id),
        )
    ).fetchall()
    found = {r["item_id"]: r for r in rows}
    if set(referenced) - set(found):
        raise ContextError("a referenced item is not in this matter")
    if any(found[d]["status"] not in _OPEN for d in item.depends_on):
        raise ContextError("an item cannot depend on a rejected, superseded or stale item")
    if item.supersedes is not None:
        replaced = found[item.supersedes]
        if replaced["status"] != ItemStatus.APPROVED or ContextKind(replaced["kind"]) != item.kind:
            raise ContextError("only an approved item of the same kind can be superseded")
    if item.source_run_id is not None:
        run = await (
            await conn.execute(
                "SELECT 1 FROM workflow_runs"
                " WHERE run_id = %s AND tenant_id = %s AND matter_id = %s",
                (item.source_run_id, tenant_id, matter_id),
            )
        ).fetchone()
        if run is None:
            raise ContextError("the source run is not in this matter")


async def _supersede(conn: Connection, item_id: uuid.UUID, version: int) -> list[uuid.UUID]:
    rows = await (
        await conn.execute(
            "UPDATE context_items SET status = 'superseded', status_version = %s"
            " WHERE item_id = %s AND status = 'approved' RETURNING item_id",
            (version, item_id),
        )
    ).fetchall()
    return [r["item_id"] for r in rows]


async def _mark_stale(
    conn: Connection, withdrawn: Sequence[uuid.UUID], version: int
) -> list[uuid.UUID]:
    """Every open item that depends, directly or transitively, on a withdrawn item."""
    if not withdrawn:
        return []
    rows = await (
        await conn.execute(
            "WITH RECURSIVE dependants AS ("
            " SELECT d.item_id FROM context_dependencies d WHERE d.depends_on = ANY(%s)"
            " UNION"
            " SELECT d.item_id FROM context_dependencies d"
            "  JOIN dependants x ON d.depends_on = x.item_id)"
            " UPDATE context_items SET status = 'stale', status_version = %s"
            " WHERE item_id IN (SELECT item_id FROM dependants)"
            " AND status IN ('proposed', 'approved') RETURNING item_id",
            (list(withdrawn), version),
        )
    ).fetchall()
    return [r["item_id"] for r in rows]


async def _runs_shown(conn: Connection, item_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    if not item_ids:
        return []
    rows = await (
        await conn.execute(
            "SELECT DISTINCT run_id FROM run_context_items WHERE item_id = ANY(%s)",
            (list(item_ids),),
        )
    ).fetchall()
    return [r["run_id"] for r in rows]


async def _contradicted(conn: Connection, approved: ContextItem) -> list[uuid.UUID]:
    rows = await (
        await conn.execute(
            _ITEM + " WHERE i.matter_id = %s AND i.status = 'approved' AND i.item_id <> %s",
            (approved.matter_id, approved.item_id),
        )
    ).fetchall()
    return [r["item_id"] for r in rows if contradicts(approved, _item(r))]


async def _event(
    conn: Connection,
    matter_id: uuid.UUID,
    version: int,
    changed: dict[uuid.UUID, ItemStatus],
    decision: tuple[Actor, uuid.UUID | None, str | None],
) -> None:
    """One history event per changed item; the decided item's event keeps the decision's
    note, so a later decision never erases an earlier one's rationale."""
    actor, decided, note = decision
    for item_id, status in changed.items():
        await conn.execute(
            "INSERT INTO context_events (matter_id, version, item_id, status, actor, note)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (
                matter_id,
                version,
                item_id,
                status,
                actor.user_id,
                note if item_id == decided else None,
            ),
        )


def _item(row: dict[str, Any]) -> ContextItem:
    return ContextItem(
        item_id=row["item_id"],
        matter_id=row["matter_id"],
        kind=row["kind"],
        subject=row["subject"],
        text=row["text"],
        evidence_ids=tuple(row["evidence_ids"]),
        source=row["source"],
        source_run_id=row["source_run_id"],
        supersedes=row["supersedes"],
        depends_on=tuple(row["depends_on"]),
        content_sha256=row["content_sha256"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        status=row["status"],
        status_version=row["status_version"],
        note=row["note"],
    )
