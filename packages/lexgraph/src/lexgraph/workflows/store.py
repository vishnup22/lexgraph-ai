"""Workflow persistence: runs, step outputs, context packages, model calls and gates."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from lexgraph.common.hashing import sha256_json
from lexgraph.gateway.gateway import Budget
from lexgraph.persistence.database import Connection, Database
from lexgraph.workflows.model import ContextPackage, RunStatus, StepContext, StepResult


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: uuid.UUID
    tenant_id: str
    matter_id: uuid.UUID
    workflow_type: str
    workflow_version: int
    status: RunStatus
    input: dict[str, Any]
    snapshot_id: int
    budget: dict[str, int]
    next_step: int
    step_attempts: int
    cancel_requested: bool
    error: str | None
    created_by: uuid.UUID
    created_at: datetime


def run_from_row(row: dict[str, Any]) -> RunRecord:
    return RunRecord(
        run_id=row["run_id"],
        tenant_id=row["tenant_id"],
        matter_id=row["matter_id"],
        workflow_type=row["workflow_type"],
        workflow_version=row["workflow_version"],
        status=RunStatus(row["status"]),
        input=row["input"],
        snapshot_id=row["snapshot_id"],
        budget=row["budget"],
        next_step=row["next_step"],
        step_attempts=row["step_attempts"],
        cancel_requested=row["cancel_requested"],
        error=row["error"],
        created_by=row["created_by"],
        created_at=row["created_at"],
    )


def budget_from(data: dict[str, int]) -> Budget:
    return Budget(
        max_calls=data["max_calls"],
        max_input_tokens=data["max_input_tokens"],
        max_output_tokens=data["max_output_tokens"],
        calls=data["calls"],
        input_tokens=data["input_tokens"],
        output_tokens=data["output_tokens"],
    )


def budget_state(budget: Budget) -> dict[str, int]:
    return {
        "max_calls": budget.max_calls,
        "max_input_tokens": budget.max_input_tokens,
        "max_output_tokens": budget.max_output_tokens,
        "calls": budget.calls,
        "input_tokens": budget.input_tokens,
        "output_tokens": budget.output_tokens,
    }


@dataclass(frozen=True, slots=True)
class FailedAttempt:
    """A step attempt that produced no stored output."""

    index: int
    error: str
    context: StepContext
    retry: bool


async def _insert_calls(conn: Connection, run: RunRecord, index: int, ctx: StepContext) -> None:
    """A NUL in a record (a provider's text) is stored as U+FFFD: refusing it would also lose
    the count of the failed attempt, and the run would be repeated for ever."""
    for record in ctx.budget.records:
        fields = {
            name: value.replace("\x00", "\ufffd") if isinstance(value, str) else value
            for name, value in record.model_dump(mode="json").items()
        }
        await conn.execute(
            "INSERT INTO model_calls (run_id, step_index, record) VALUES (%s, %s, %s)",
            (run.run_id, index, Jsonb(fields)),
        )


class WorkflowStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    async def claim(
        self, worker: str, lease: timedelta, run_id: uuid.UUID | None = None
    ) -> RunRecord | None:
        """Atomically lease one runnable run (pending, or running with an expired lease);
        with ``run_id``, only that run."""
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "UPDATE workflow_runs SET status = 'running', lease_owner = %s,"
                    " lease_expires_at = now() + %s, updated_at = now()"
                    " WHERE run_id = (SELECT run_id FROM workflow_runs"
                    "  WHERE (status = 'pending'"
                    "   OR (status = 'running' AND lease_expires_at < now()))"
                    "   AND (%s::uuid IS NULL OR run_id = %s)"
                    "  ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)"
                    " RETURNING *",
                    (worker, lease, run_id, run_id),
                )
            ).fetchone()
        return run_from_row(row) if row else None

    async def renew(self, run_id: uuid.UUID, worker: str, lease: timedelta) -> RunRecord | None:
        """Extend our lease; None if the lease was lost or the run was cancelled."""
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "UPDATE workflow_runs SET lease_expires_at = now() + %s, updated_at = now()"
                    " WHERE run_id = %s AND lease_owner = %s AND status = 'running' RETURNING *",
                    (lease, run_id, worker),
                )
            ).fetchone()
        return run_from_row(row) if row else None

    async def outputs(self, run_id: uuid.UUID) -> dict[str, Any]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT step_name, output FROM workflow_steps"
                    " WHERE run_id = %s AND NOT superseded ORDER BY step_index",
                    (run_id,),
                )
            ).fetchall()
        return {r["step_name"]: r["output"] for r in rows}

    async def complete_step(self, run: RunRecord, worker: str, result: StepResult) -> bool:
        """Persist a step result atomically. False if our lease was lost (nothing written)."""
        index, name, output, ctx, gate = (
            result.index,
            result.name,
            result.output,
            result.context,
            result.gate,
        )
        if gate:
            status = RunStatus.AWAITING_APPROVAL
        else:
            status = RunStatus.COMPLETED if result.final else RunStatus.RUNNING
        async with self._db.transaction() as conn:
            owned = await (
                await conn.execute(
                    "UPDATE workflow_runs SET next_step = %s, step_attempts = 0, budget = %s,"
                    " status = %s, updated_at = now(),"
                    " lease_owner = CASE WHEN %s THEN lease_owner END,"
                    " lease_expires_at = CASE WHEN %s THEN lease_expires_at END"
                    " WHERE run_id = %s AND lease_owner = %s AND status = 'running'"
                    " RETURNING run_id",
                    (
                        index + 1,
                        Jsonb(budget_state(ctx.budget)),
                        status,
                        status is RunStatus.RUNNING,
                        status is RunStatus.RUNNING,
                        run.run_id,
                        worker,
                    ),
                )
            ).fetchone()
            if owned is None:
                return False
            digest = sha256_json(output)
            await conn.execute(
                "INSERT INTO workflow_steps (run_id, step_index, step_name, output, output_sha256)"
                " VALUES (%s, %s, %s, %s, %s)",
                (run.run_id, index, name, Jsonb(output), digest),
            )
            await self._write_audit_trail(conn, run, index, ctx)
            if gate:
                await conn.execute(
                    "INSERT INTO approval_gates (gate_id, run_id, step_index, gate_type,"
                    " subject_sha256, status) SELECT %s, %s, %s, %s, %s,"
                    " CASE WHEN approvals_invalidated THEN 'invalidated' ELSE 'pending' END"
                    " FROM workflow_runs WHERE run_id = %s",
                    (uuid.uuid4(), run.run_id, index, gate, digest, run.run_id),
                )
        return True

    async def _write_audit_trail(
        self, conn: Connection, run: RunRecord, index: int, ctx: StepContext
    ) -> None:
        for package in ctx.packages:
            await self._insert_package(conn, run, index, package)
        await _insert_calls(conn, run, index, ctx)

    async def _insert_package(
        self, conn: Connection, run: RunRecord, index: int, package: ContextPackage
    ) -> None:
        await conn.execute(
            "INSERT INTO context_packages (package_id, run_id, step_index, prompt_key,"
            " snapshot_id, evidence_ids, content) VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (run_id, step_index, package_id) DO NOTHING",
            (
                package.package_id,
                run.run_id,
                index,
                package.prompt_key,
                run.snapshot_id,
                list(package.evidence_ids),
                Jsonb(package.content),
            ),
        )

    async def finish(
        self, run: RunRecord, worker: str, status: RunStatus, error: str | None = None
    ) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE workflow_runs SET status = %s, error = %s, lease_owner = NULL,"
                " lease_expires_at = NULL, updated_at = now()"
                " WHERE run_id = %s AND lease_owner = %s",
                (status, error, run.run_id, worker),
            )

    async def record_failed_attempt(
        self, run: RunRecord, worker: str, attempt: FailedAttempt
    ) -> None:
        """Record the attempt with the budget it spent and the model calls it made, so a
        retry cannot spend them again and the audit trail shows them."""
        status = RunStatus.PENDING if attempt.retry else RunStatus.FAILED
        async with self._db.transaction() as conn:
            owned = await (
                await conn.execute(
                    "UPDATE workflow_runs SET status = %s, error = %s, budget = %s,"
                    " step_attempts = step_attempts + 1,"
                    " lease_owner = NULL, lease_expires_at = NULL, updated_at = now()"
                    " WHERE run_id = %s AND lease_owner = %s RETURNING run_id",
                    (
                        status,
                        attempt.error.replace("\x00", "\ufffd"),
                        Jsonb(budget_state(attempt.context.budget)),
                        run.run_id,
                        worker,
                    ),
                )
            ).fetchone()
            if owned is not None:
                await _insert_calls(conn, run, attempt.index, attempt.context)

    async def gates(self, run_id: uuid.UUID) -> list[dict[str, Any]]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT gate_id, step_index, gate_type, subject_sha256, status, decided_by,"
                    " decided_at, rationale, created_at FROM approval_gates"
                    " WHERE run_id = %s ORDER BY created_at",
                    (run_id,),
                )
            ).fetchall()
        return [dict(r) for r in rows]

    async def steps(self, run_id: uuid.UUID) -> list[dict[str, Any]]:
        """Current (non-superseded) step outputs with their hashes, in order."""
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT step_index, step_name, output, output_sha256, completed_at"
                    " FROM workflow_steps WHERE run_id = %s AND NOT superseded"
                    " ORDER BY step_index",
                    (run_id,),
                )
            ).fetchall()
        return [dict(r) for r in rows]

    async def runs_for_matter(
        self, tenant_id: str, matter_id: uuid.UUID, limit: int = 100
    ) -> list[RunRecord]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM workflow_runs WHERE tenant_id = %s AND matter_id = %s"
                    " ORDER BY created_at DESC LIMIT %s",
                    (tenant_id, matter_id, limit),
                )
            ).fetchall()
        return [run_from_row(r) for r in rows]

    async def cancel_requested(self, run_id: uuid.UUID) -> bool:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT cancel_requested FROM workflow_runs WHERE run_id = %s", (run_id,)
                )
            ).fetchone()
        return bool(row and row["cancel_requested"])

    async def get(self, tenant_id: str, run_id: uuid.UUID) -> RunRecord | None:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT * FROM workflow_runs WHERE run_id = %s AND tenant_id = %s",
                    (run_id, tenant_id),
                )
            ).fetchone()
        return run_from_row(row) if row else None
