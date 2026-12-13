"""Human approval gates (WP11). Enforced in code; no model or automated actor can decide.

* Only an authenticated attorney who is a member of the run's matter may decide.
* The decision names the SHA-256 of the artifact the reviewer saw; if it differs from the
  gated output, the decision is refused (the reviewer must look at the current artifact).
* Rewinding a run to an earlier step supersedes that step and every later step, and
  invalidates every gate on them: an approval never survives a change to what it approved.
* Every decision is also recorded as a review of the report (LEX-008), bound to the step
  row it was made on.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from lexgraph.common.errors import ApprovalError, AuthorizationError, InvalidTransitionError
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit
from lexgraph.workflows.model import GateStatus, RunStatus

_MAX_RATIONALE_CHARS = 10_000


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    """One attorney review, exactly as stored (LEX-008). Run targets carry the step row."""

    matter_id: uuid.UUID
    target_type: str
    target_id: str
    target_sha256: str
    action: str
    comment: str
    run_id: uuid.UUID | None = None
    step_id: int | None = None
    gate_id: uuid.UUID | None = None
    follow_up_run_id: uuid.UUID | None = None


async def insert_review(conn: Connection, actor: Actor, record: ReviewRecord) -> uuid.UUID:
    """Append a review and its audit record in the caller's transaction."""
    review_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO reviews (review_id, tenant_id, matter_id, run_id, step_id, gate_id,"
        " target_type, target_id, target_sha256, action, comment, reviewer, follow_up_run_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            review_id,
            actor.tenant_id,
            record.matter_id,
            record.run_id,
            record.step_id,
            record.gate_id,
            record.target_type,
            record.target_id,
            record.target_sha256,
            record.action,
            record.comment,
            actor.user_id,
            record.follow_up_run_id,
        ),
    )
    detail = {
        "review_id": str(review_id),
        "target_type": record.target_type,
        "target_sha256": record.target_sha256,
        "run_id": str(record.run_id) if record.run_id else None,
        "follow_up_run_id": str(record.follow_up_run_id) if record.follow_up_run_id else None,
    }
    await audit(conn, actor, f"review.{record.action}", record.target_id, detail)
    return review_id


async def invalidate_approvals(conn: Connection, run_ids: Sequence[uuid.UUID]) -> int:
    """Something these runs were shown has changed (LEX-004 matter context): inside the
    caller's transaction, invalidate their pending and approved gates, and mark the runs so
    that any gate they create later is created invalidated. Returns the gates invalidated."""
    if not run_ids:
        return 0
    await conn.execute(
        "UPDATE workflow_runs SET approvals_invalidated = true WHERE run_id = ANY(%s)",
        (list(run_ids),),
    )
    result = await conn.execute(
        "UPDATE approval_gates SET status = 'invalidated'"
        " WHERE run_id = ANY(%s) AND status IN ('pending', 'approved')",
        (list(run_ids),),
    )
    return result.rowcount


class ApprovalService:
    def __init__(self, database: Database, security: SecurityRepository) -> None:
        self._db = database
        self._security = security

    async def _gate(self, actor: Actor, gate_id: uuid.UUID) -> dict[str, Any]:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT g.*, r.matter_id, r.status AS run_status FROM approval_gates g"
                    " JOIN workflow_runs r ON r.run_id = g.run_id"
                    " WHERE g.gate_id = %s AND r.tenant_id = %s",
                    (gate_id, actor.tenant_id),
                )
            ).fetchone()
        if row is None:
            raise AuthorizationError("gate not found")
        return dict(row)

    async def decide(
        self,
        actor: Actor,
        gate_id: uuid.UUID,
        *,
        approve: bool,
        subject_sha256: str,
        rationale: str,
    ) -> GateStatus:
        status, _review = await self.review_decision(
            actor, gate_id, approve=approve, subject_sha256=subject_sha256, rationale=rationale
        )
        return status

    async def review_decision(
        self,
        actor: Actor,
        gate_id: uuid.UUID,
        *,
        approve: bool,
        subject_sha256: str,
        rationale: str,
    ) -> tuple[GateStatus, uuid.UUID]:
        """Decide a gate; returns the decision and the id of the review that records it."""
        actor.require(Permission.APPROVE_OUTPUT)
        if not rationale.strip() or len(rationale) > _MAX_RATIONALE_CHARS:
            raise ApprovalError("a rationale (1-10000 characters) is required for every decision")
        gate = await self._gate(actor, gate_id)
        await self._security.require_matter(actor, gate["matter_id"], Permission.APPROVE_OUTPUT)
        status = GateStatus.APPROVED if approve else GateStatus.REJECTED
        run_status = RunStatus.PENDING if approve else RunStatus.REJECTED
        async with self._db.transaction() as conn:
            # Lock order everywhere: run row, then gate (rewind takes the run row first too),
            # so a decision racing a revision waits instead of deadlocking.
            await conn.execute(
                "SELECT 1 FROM workflow_runs WHERE run_id = %s FOR UPDATE", (gate["run_id"],)
            )
            locked = await (
                await conn.execute(
                    "SELECT g.status, g.subject_sha256, s.step_id FROM approval_gates g"
                    " LEFT JOIN workflow_steps s ON s.run_id = g.run_id"
                    "  AND s.step_index = g.step_index AND NOT s.superseded"
                    " WHERE g.gate_id = %s FOR UPDATE OF g",
                    (gate_id,),
                )
            ).fetchone()
            if locked is None or locked["status"] != GateStatus.PENDING:
                raise ApprovalError("gate is not pending")
            if locked["subject_sha256"] != subject_sha256:
                raise ApprovalError("the artifact changed since it was shown; review it again")
            await conn.execute(
                "UPDATE approval_gates SET status = %s, decided_by = %s, decided_at = now(),"
                " rationale = %s WHERE gate_id = %s",
                (status, actor.user_id, rationale, gate_id),
            )
            await conn.execute(
                "UPDATE workflow_runs SET status = %s, updated_at = now()"
                " WHERE run_id = %s AND status = 'awaiting_approval'",
                (run_status, gate["run_id"]),
            )
            detail = {"run_id": str(gate["run_id"]), "subject_sha256": subject_sha256}
            await audit(conn, actor, f"gate.{status.value}", str(gate_id), detail)
            review = ReviewRecord(
                matter_id=gate["matter_id"],
                target_type="report",
                target_id="report",
                target_sha256=subject_sha256,
                action="approve" if approve else "reject",
                comment=rationale,
                run_id=gate["run_id"],
                step_id=locked["step_id"],
                gate_id=gate_id,
            )
            review_id = await insert_review(conn, actor, review)
        return status, review_id

    async def rewind(self, actor: Actor, run_id: uuid.UUID, step_index: int) -> int:
        """Re-run from ``step_index``. Returns the number of gates invalidated."""
        async with self._db.transaction() as conn:
            return await self.rewind_within(conn, actor, run_id, step_index)

    async def rewind_within(
        self, conn: Connection, actor: Actor, run_id: uuid.UUID, step_index: int
    ) -> int:
        """``rewind`` inside the caller's transaction (a revision request records its review
        in the same transaction)."""
        row = await (
            await conn.execute(
                "SELECT matter_id, status, next_step FROM workflow_runs"
                " WHERE run_id = %s AND tenant_id = %s FOR UPDATE",
                (run_id, actor.tenant_id),
            )
        ).fetchone()
        if row is None:
            raise AuthorizationError("run not found")
        await self._security.require_matter(actor, row["matter_id"], Permission.RUN_WORKFLOW)
        if row["status"] in (RunStatus.RUNNING, RunStatus.CANCELLED):
            raise InvalidTransitionError(f"cannot rewind a {row['status']} run")
        if not 0 <= step_index < row["next_step"]:
            raise InvalidTransitionError("can only rewind to a completed step")
        await conn.execute(
            "UPDATE workflow_steps SET superseded = true"
            " WHERE run_id = %s AND step_index >= %s AND NOT superseded",
            (run_id, step_index),
        )
        invalidated = await conn.execute(
            "UPDATE approval_gates SET status = 'invalidated' WHERE run_id = %s"
            " AND step_index >= %s AND status IN ('pending', 'approved')",
            (run_id, step_index),
        )
        await conn.execute(
            "UPDATE workflow_runs SET status = 'pending', next_step = %s, step_attempts = 0,"
            " error = NULL, updated_at = now() WHERE run_id = %s",
            (step_index, run_id),
        )
        detail = {"step_index": step_index, "invalidated": invalidated.rowcount}
        await audit(conn, actor, "workflow.rewind", str(run_id), detail)
        return invalidated.rowcount
