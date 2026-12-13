"""The attorney's review inbox (LEX-010): runs waiting at an approval gate, in the matters the
actor belongs to. Read-only; deciding stays with the gate and review services."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Permission

MAX_INBOX = 100


class AwaitingReview(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: uuid.UUID
    matter_id: uuid.UUID
    matter_name: str
    workflow_type: str
    gate_id: uuid.UUID
    waiting_since: datetime


class Inbox(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[AwaitingReview]
    truncated: bool  # more results are waiting than were returned


async def awaiting_review(database: Database, actor: Actor, limit: int) -> Inbox:
    """Pending gates of runs in the actor's matters (tenant and membership enforced here),
    oldest first, at most ``limit`` (capped at ``MAX_INBOX``); says when there are more."""
    actor.require(Permission.VIEW_MATTER)
    shown = max(1, min(limit, MAX_INBOX))
    async with database.transaction() as conn:
        rows = await (
            await conn.execute(
                "SELECT r.run_id, r.matter_id, m.name AS matter_name, r.workflow_type,"
                " g.gate_id, g.created_at AS waiting_since"
                " FROM approval_gates g"
                " JOIN workflow_runs r ON r.run_id = g.run_id"
                " JOIN matters m ON m.matter_id = r.matter_id AND m.tenant_id = r.tenant_id"
                " JOIN matter_members mm ON mm.matter_id = m.matter_id AND mm.user_id = %s"
                " WHERE r.tenant_id = %s AND g.status = 'pending'"
                " AND r.status = 'awaiting_approval'"
                " ORDER BY g.created_at LIMIT %s",
                (actor.user_id, actor.tenant_id, shown + 1),
            )
        ).fetchall()
    items = [AwaitingReview.model_validate(r) for r in rows[:shown]]
    return Inbox(items=items, truncated=len(rows) > shown)
