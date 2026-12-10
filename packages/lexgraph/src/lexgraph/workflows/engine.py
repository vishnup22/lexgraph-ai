"""Workflow engine: start runs, and execute them step by step under leases.

Execution guarantees:
* At most one worker executes a run at a time (lease taken with FOR UPDATE SKIP LOCKED;
  every write re-checks lease ownership). A crashed worker's lease expires and another
  worker resumes from the last persisted step.
* A step's output, context packages, model-call records and budget are committed in one
  transaction, so a resumed run never sees partial step results.
* Cancellation is checked before every step. A step failure is retried at most
  ``StepSpec.max_attempts`` times; budget exhaustion is never retried.
"""

import uuid
from collections.abc import Mapping
from datetime import timedelta

from psycopg.types.json import Jsonb

from lexgraph.common.errors import AuthorizationError, BudgetExceededError, InvalidTransitionError
from lexgraph.gateway.gateway import Budget
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit
from lexgraph.workflows.model import (
    TERMINAL,
    RunRequest,
    RunStatus,
    StepContext,
    StepResult,
    WorkflowDefinition,
)
from lexgraph.workflows.store import (
    RunRecord,
    WorkflowStore,
    budget_from,
    budget_state,
)

DEFAULT_LEASE = timedelta(minutes=10)


class WorkflowEngine:
    def __init__(
        self,
        store: WorkflowStore,
        security: SecurityRepository,
        definitions: Mapping[str, WorkflowDefinition],
        *,
        worker_id: str,
        lease: timedelta = DEFAULT_LEASE,
    ) -> None:
        self._store = store
        self._security = security
        self._definitions = dict(definitions)
        self._worker = worker_id
        self._lease = lease

    async def start(self, actor: Actor, request: RunRequest) -> uuid.UUID:
        await self._security.require_matter(actor, request.matter_id, Permission.RUN_WORKFLOW)
        definition = self._definitions.get(request.workflow_type)
        if definition is None:
            raise InvalidTransitionError(f"unknown workflow type {request.workflow_type!r}")
        validated = definition.input_model.model_validate(request.payload)
        limits = request.limits
        budget = Budget(limits.max_calls, limits.max_input_tokens, limits.max_output_tokens)
        run_id = uuid.uuid4()
        async with self._store.database.transaction() as conn:
            await conn.execute(
                "INSERT INTO workflow_runs (run_id, tenant_id, matter_id, workflow_type,"
                " workflow_version, status, input, snapshot_id, budget, created_by)"
                " VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s)",
                (
                    run_id,
                    actor.tenant_id,
                    request.matter_id,
                    request.workflow_type,
                    definition.version,
                    Jsonb(validated.model_dump(mode="json")),
                    request.snapshot_id,
                    Jsonb(budget_state(budget)),
                    actor.user_id,
                ),
            )
            detail = {"type": request.workflow_type, "snapshot_id": request.snapshot_id}
            await audit(conn, actor, "workflow.start", str(run_id), detail)
        return run_id

    async def cancel(self, actor: Actor, run_id: uuid.UUID) -> None:
        run = await self.get_run(actor, run_id, Permission.RUN_WORKFLOW)
        if run.status in TERMINAL:
            raise InvalidTransitionError(f"run is already {run.status}")
        async with self._store.database.transaction() as conn:
            await conn.execute(
                "UPDATE workflow_runs SET cancel_requested = true,"
                " status = CASE WHEN status IN ('pending', 'awaiting_approval')"
                "  THEN 'cancelled' ELSE status END,"
                " updated_at = now() WHERE run_id = %s",
                (run_id,),
            )
            await conn.execute(
                "UPDATE approval_gates SET status = 'invalidated'"
                " WHERE run_id = %s AND status = 'pending'",
                (run_id,),
            )
            await audit(conn, actor, "workflow.cancel", str(run_id))

    async def get_run(
        self, actor: Actor, run_id: uuid.UUID, permission: Permission = Permission.VIEW_MATTER
    ) -> RunRecord:
        run = await self._store.get(actor.tenant_id, run_id)
        if run is None:
            raise AuthorizationError("run not found")
        await self._security.require_matter(actor, run.matter_id, permission)
        return run

    async def run_next(self) -> uuid.UUID | None:
        """Claim one runnable run and execute it until it stops. Returns its id, if any."""
        run = await self._store.claim(self._worker, self._lease)
        if run is None:
            return None
        definition = self._definitions.get(run.workflow_type)
        if definition is None or definition.version != run.workflow_version:
            await self._store.finish(
                run, self._worker, RunStatus.FAILED, "workflow definition version is not available"
            )
            return run.run_id
        await self._execute(run, definition)
        return run.run_id

    async def _execute(self, run: RunRecord, definition: WorkflowDefinition) -> None:
        while run.next_step < len(definition.steps):
            if run.cancel_requested:
                await self._store.finish(run, self._worker, RunStatus.CANCELLED)
                return
            stopped = await self._run_step(run, definition)
            if stopped:
                return
            renewed = await self._store.renew(run.run_id, self._worker, self._lease)
            if renewed is None:
                return  # lease lost or run changed under us: stop without writing
            run = renewed
        await self._store.finish(run, self._worker, RunStatus.COMPLETED)

    async def _run_step(self, run: RunRecord, definition: WorkflowDefinition) -> bool:
        """Execute ``run.next_step``. True if the run stopped (gate, failure, lost lease)."""
        index = run.next_step
        spec = definition.steps[index]
        ctx = StepContext(
            run_id=run.run_id,
            tenant_id=run.tenant_id,
            matter_id=run.matter_id,
            snapshot_id=run.snapshot_id,
            input=run.input,
            outputs=await self._store.outputs(run.run_id),
            budget=budget_from(run.budget),
        )
        try:
            output = await spec.run(ctx)
        except BudgetExceededError as error:
            await self._store.record_failed_attempt(
                run, self._worker, f"{spec.name}: {error}", retry=False
            )
            return True
        except Exception as error:
            # Any step failure is recorded on the run (bounded retry, then failed); it is
            # never swallowed, and a failed step never produces an output.
            retry = run.step_attempts + 1 < spec.max_attempts
            message = f"{spec.name}: {type(error).__name__}: {error}"
            await self._store.record_failed_attempt(run, self._worker, message, retry=retry)
            return True
        result = StepResult(
            index=index,
            name=spec.name,
            output=output.model_dump(mode="json"),
            context=ctx,
            gate=spec.gate,
            final=index == len(definition.steps) - 1,
        )
        written = await self._store.complete_step(run, self._worker, result)
        return not written or result.gate is not None or result.final
