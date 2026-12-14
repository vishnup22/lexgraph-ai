"""Workflow engine: start runs, and execute them step by step under leases.

Execution guarantees:
* At most one worker executes a run at a time (lease taken with FOR UPDATE SKIP LOCKED;
  every write re-checks lease ownership). A crashed worker's lease expires and another
  worker resumes from the last persisted step.
* A step's output, context packages, model-call records and budget are committed in one
  transaction, so a resumed run never sees partial step results.
* The run's creator is re-authorized (active, same tenant, matter member, may run
  workflows) before every step, inside steps before every retrieval, evidence load and
  model call (``StepContext.checkpoint``), and again before a step's output is stored. A
  revoked run fails without retry and the refusal is audited. A model request already in
  flight when access is revoked is not recalled (the provider has received it); its result
  is discarded at the next check and never stored.
* A run's budget may not exceed the deployment's ceiling (``ceiling``, itself bounded by
  ``HARD_CEILING``); a larger request is refused, never clamped. A run that asks for no
  particular budget gets the default budget, capped at the ceiling.
* Cancellation is checked before every step. A step failure is retried at most
  ``StepSpec.max_attempts`` times; budget exhaustion is never retried. A failed attempt
  keeps the budget it spent and the model calls it made.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from lexgraph.common.errors import (
    AuthorizationError,
    BudgetExceededError,
    InvalidTextError,
    InvalidTransitionError,
    PolicyViolationError,
    RunCancelledError,
)
from lexgraph.gateway.gateway import Budget
from lexgraph.persistence.database import Connection
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, audit
from lexgraph.workflows.model import (
    HARD_CEILING,
    TERMINAL,
    BudgetLimits,
    RunRequest,
    RunStatus,
    StepContext,
    StepResult,
    WorkflowDefinition,
)
from lexgraph.workflows.store import (
    FailedAttempt,
    RunRecord,
    WorkflowStore,
    budget_from,
    budget_state,
)

DEFAULT_LEASE = timedelta(minutes=10)

# Called inside the transaction that creates a run, with the new run's id.
RunLink = Callable[[Connection, uuid.UUID], Awaitable[None]]

_REVOKED = "run creator is no longer authorized for this matter"


def _within(requested: BudgetLimits | None, ceiling: BudgetLimits) -> BudgetLimits:
    """The run's budget limits: the request's, refused if any exceeds the ceiling."""
    if requested is None:
        default = BudgetLimits()
        return BudgetLimits(
            max_calls=min(default.max_calls, ceiling.max_calls),
            max_input_tokens=min(default.max_input_tokens, ceiling.max_input_tokens),
            max_output_tokens=min(default.max_output_tokens, ceiling.max_output_tokens),
        )
    over = [
        f"{name} {value} > {getattr(ceiling, name)}"
        for name, value in requested
        if value > getattr(ceiling, name)
    ]
    if over:
        raise PolicyViolationError(f"requested budget exceeds the deployment limit: {over}")
    return requested


class WorkflowEngine:
    def __init__(
        self,
        store: WorkflowStore,
        security: SecurityRepository,
        definitions: Mapping[str, WorkflowDefinition],
        *,
        worker_id: str,
        ceiling: BudgetLimits = HARD_CEILING,
    ) -> None:
        self._ceiling = ceiling
        self._store = store
        self._security = security
        self._definitions = dict(definitions)
        self._worker = worker_id
        self._lease = DEFAULT_LEASE

    def step_index(self, run: RunRecord, step_name: str) -> int | None:
        """The index of ``step_name`` in the definition version the run executes."""
        current = self._definitions.get(run.workflow_type)
        definition = current.for_version(run.workflow_version) if current else None
        names = [s.name for s in definition.steps] if definition else []
        return names.index(step_name) if step_name in names else None

    def current_version(self, workflow_type: str) -> int:
        """The definition version a new run of ``workflow_type`` executes."""
        return self._definitions[workflow_type].version

    async def start(
        self, actor: Actor, request: RunRequest, link: RunLink | None = None
    ) -> uuid.UUID:
        """Create a pending run. ``link`` runs in the same transaction, after the run row
        exists (a review that requests research records its follow-up run atomically)."""
        await self._security.require_matter(actor, request.matter_id, Permission.RUN_WORKFLOW)
        definition = self._definitions.get(request.workflow_type)
        if definition is None:
            raise InvalidTransitionError(f"unknown workflow type {request.workflow_type!r}")
        validated = definition.input_model.model_validate(request.payload)
        if definition.admit is not None:
            definition.admit(validated)
        limits = _within(request.limits, self._ceiling)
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
            if link is not None:
                await link(conn, run_id)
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

    async def run_next(self, run_id: uuid.UUID | None = None) -> uuid.UUID | None:
        """Claim one runnable run (with ``run_id``, only that one) and execute it until it
        stops. Returns its id, if any."""
        run = await self._store.claim(self._worker, self._lease, run_id)
        if run is None:
            return None
        current = self._definitions.get(run.workflow_type)
        definition = current.for_version(run.workflow_version) if current else None
        if definition is None:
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
            if not await self._creator_authorized(run):
                return
            stopped = await self._run_step(run, definition)
            if stopped:
                return
            renewed = await self._store.renew(run.run_id, self._worker, self._lease)
            if renewed is None:
                return  # lease lost or run changed under us: stop without writing
            run = renewed
        await self._store.finish(run, self._worker, RunStatus.COMPLETED)

    async def _creator_authorized(self, run: RunRecord) -> bool:
        if await self._security.may_run(run.created_by, run.tenant_id, run.matter_id):
            return True
        await self._deny(run)
        return False

    async def _deny(self, run: RunRecord) -> None:
        """Fail the run for revoked access, without retry, and audit the refusal."""
        who = (run.tenant_id, run.created_by)
        await self._security.record_denial(who, f"workflow_run:{run.run_id}", _REVOKED)
        await self._store.finish(run, self._worker, RunStatus.FAILED, _REVOKED)

    def _authorizer(self, run: RunRecord) -> Callable[[], Awaitable[None]]:
        async def authorize() -> None:
            if not await self._security.may_run(run.created_by, run.tenant_id, run.matter_id):
                raise AuthorizationError(_REVOKED)
            if await self._store.cancel_requested(run.run_id):
                raise RunCancelledError("the run was cancelled")

        return authorize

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
            authorize=self._authorizer(run),
        )
        try:
            output = await spec.run(ctx)
        except AuthorizationError:
            await self._deny(run)
            return True
        except RunCancelledError:  # cancelled mid-step: nothing of the step is stored
            await self._store.finish(run, self._worker, RunStatus.CANCELLED)
            return True
        except BudgetExceededError as error:
            failure = FailedAttempt(index, f"{spec.name}: {error}", ctx, retry=False)
            await self._store.record_failed_attempt(run, self._worker, failure)
            return True
        except Exception as error:
            # Any step failure is recorded on the run (bounded retry, then failed); it is
            # never swallowed, and a failed step never produces an output.
            message = f"{spec.name}: {type(error).__name__}: {error}"
            retry = run.step_attempts + 1 < spec.max_attempts
            failure = FailedAttempt(index, message, ctx, retry=retry)
            await self._store.record_failed_attempt(run, self._worker, failure)
            return True
        if not await self._creator_authorized(run):
            return True  # revoked while the step ran: its output is never stored
        return await self._store_output(run, definition, ctx, output)

    async def _store_output(
        self, run: RunRecord, definition: WorkflowDefinition, ctx: StepContext, output: BaseModel
    ) -> bool:
        """Persist the step's output. True if the run stopped."""
        index = run.next_step
        spec = definition.steps[index]
        result = StepResult(
            index=index,
            name=spec.name,
            output=output.model_dump(mode="json"),
            context=ctx,
            gate=spec.gate,
            final=index == len(definition.steps) - 1,
        )
        try:
            written = await self._store.complete_step(run, self._worker, result)
        except InvalidTextError as error:
            # The output can never be stored (a model returned a NUL). Without a counted
            # attempt the run would be reclaimed and repeated for ever.
            retry = run.step_attempts + 1 < spec.max_attempts
            failure = FailedAttempt(index, f"{spec.name}: {error}", ctx, retry=retry)
            await self._store.record_failed_attempt(run, self._worker, failure)
            return True
        return not written or result.gate is not None or result.final
