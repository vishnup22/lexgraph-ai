"""Human approval gates (WP11). Enforced in code; no model or automated actor can decide.

* Only an authenticated attorney who is a member of the run's matter may decide.
* The decision names the SHA-256 of the artifact the reviewer saw; if it differs from the
  gated output, the decision is refused (the reviewer must look at the current artifact).
* Rewinding a run to an earlier step supersedes that step and every later step, and
  invalidates every gate on them: an approval never survives a change to what it approved.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from lexgraph.common.errors import ApprovalError, AuthorizationError, InvalidTransitionError
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit
from lexgraph.workflows.model import GateStatus, RunStatus

_MAX_RATIONALE_CHARS = 10_000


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
        actor.require(Permission.APPROVE_OUTPUT)
        if not rationale.strip() or len(rationale) > _MAX_RATIONALE_CHARS:
            raise ApprovalError("a rationale (1-10000 characters) is required for every decision")
        gate = await self._gate(actor, gate_id)
        await self._security.require_matter(actor, gate["matter_id"], Permission.APPROVE_OUTPUT)
        status = GateStatus.APPROVED if approve else GateStatus.REJECTED
        run_status = RunStatus.PENDING if approve else RunStatus.REJECTED
        async with self._db.transaction() as conn:
            locked = await (
                await conn.execute(
                    "SELECT status, subject_sha256 FROM approval_gates"
                    " WHERE gate_id = %s FOR UPDATE",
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
        return status

    async def rewind(self, actor: Actor, run_id: uuid.UUID, step_index: int) -> int:
        """Re-run from ``step_index``. Returns the number of gates invalidated."""
        async with self._db.transaction() as conn:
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
