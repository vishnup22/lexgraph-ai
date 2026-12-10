"""Matters, workflow runs and approval gates. Authorization is enforced by the core services
on every call (tenant, matter membership, role); these handlers only translate HTTP."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lexgraph.security.model import Permission
from lexgraph.workflows.model import BudgetLimits, GateStatus, RunRequest, RunStatus
from lexgraph.workflows.store import RunRecord
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["matters"])


class CreateMatter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=300)


class AddMember(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID


class MatterView(BaseModel):
    matter_id: uuid.UUID
    name: str
    created_at: datetime


@router.get("/matters")
async def list_matters(actor: ActorDep, services: ContainerDep) -> list[MatterView]:
    return [MatterView.model_validate(m) for m in await services.security.matters_for(actor)]


@router.post("/matters", status_code=status.HTTP_201_CREATED)
async def create_matter(
    body: CreateMatter, actor: ActorDep, services: ContainerDep
) -> dict[str, uuid.UUID]:
    return {"matter_id": await services.security.create_matter(actor, body.name)}


@router.post("/matters/{matter_id}/members", status_code=status.HTTP_204_NO_CONTENT)
async def add_member(
    matter_id: uuid.UUID, body: AddMember, actor: ActorDep, services: ContainerDep
) -> None:
    await services.security.add_member(actor, matter_id, body.user_id)


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_type: str
    payload: dict[str, Any]
    limits: BudgetLimits | None = None  # None: default budget within the deployment ceiling


class RunView(BaseModel):
    run_id: uuid.UUID
    matter_id: uuid.UUID
    workflow_type: str
    status: RunStatus
    snapshot_id: int
    next_step: int
    error: str | None
    budget: dict[str, int]
    created_at: datetime


class StepView(BaseModel):
    step_index: int
    step_name: str
    output: dict[str, Any]
    output_sha256: str
    completed_at: datetime


class GateView(BaseModel):
    gate_id: uuid.UUID
    step_index: int
    gate_type: str
    subject_sha256: str
    status: GateStatus
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    rationale: str | None
    created_at: datetime


class RunDetail(BaseModel):
    run: RunView
    steps: list[StepView]
    gates: list[GateView]


def run_view(run: RunRecord) -> RunView:
    return RunView(
        run_id=run.run_id,
        matter_id=run.matter_id,
        workflow_type=run.workflow_type,
        status=run.status,
        snapshot_id=run.snapshot_id,
        next_step=run.next_step,
        error=run.error,
        budget=run.budget,
        created_at=run.created_at,
    )


@router.post("/matters/{matter_id}/runs", status_code=status.HTTP_202_ACCEPTED)
async def start_run(
    matter_id: uuid.UUID, body: StartRun, actor: ActorDep, services: ContainerDep
) -> dict[str, uuid.UUID]:
    if services.engine is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "model gateway not configured")
    snapshot = await services.snapshots.active()
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no active corpus snapshot")
    request = RunRequest(
        matter_id=matter_id,
        workflow_type=body.workflow_type,
        payload=body.payload,
        snapshot_id=snapshot.snapshot_id,
        limits=body.limits,
    )
    try:
        run_id = await services.engine.start(actor, request)
    except ValidationError as error:  # the workflow's own input model rejected the payload
        detail = error.errors(include_url=False, include_context=False, include_input=False)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail) from error
    return {"run_id": run_id}


@router.get("/matters/{matter_id}/runs")
async def list_runs(
    matter_id: uuid.UUID,
    actor: ActorDep,
    services: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[RunView]:
    await services.security.require_matter(actor, matter_id, Permission.VIEW_MATTER)
    runs = await services.workflows.runs_for_matter(actor.tenant_id, matter_id, limit)
    return [run_view(r) for r in runs]


async def _authorized_run(
    services: ContainerDep, actor: ActorDep, run_id: uuid.UUID, permission: Permission
) -> RunRecord:
    run = await services.workflows.get(actor.tenant_id, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    await services.security.require_matter(actor, run.matter_id, permission)
    return run


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, actor: ActorDep, services: ContainerDep) -> RunDetail:
    run = await _authorized_run(services, actor, run_id, Permission.VIEW_MATTER)
    steps = await services.workflows.steps(run_id)
    gates = await services.workflows.gates(run_id)
    return RunDetail(
        run=run_view(run),
        steps=[StepView.model_validate(s) for s in steps],
        gates=[GateView.model_validate(g) for g in gates],
    )


@router.post("/runs/{run_id}/cancel", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_run(run_id: uuid.UUID, actor: ActorDep, services: ContainerDep) -> None:
    if services.engine is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "model gateway not configured")
    await services.engine.cancel(actor, run_id)


class Rewind(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_index: int = Field(ge=0)


@router.post("/runs/{run_id}/rewind")
async def rewind_run(
    run_id: uuid.UUID, body: Rewind, actor: ActorDep, services: ContainerDep
) -> dict[str, int]:
    return {"invalidated_gates": await services.approvals.rewind(actor, run_id, body.step_index)}


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approve: bool
    subject_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rationale: str = Field(min_length=1, max_length=10_000)


@router.post("/gates/{gate_id}/decision")
async def decide(
    gate_id: uuid.UUID, body: Decision, actor: ActorDep, services: ContainerDep
) -> dict[str, GateStatus]:
    result = await services.approvals.decide(
        actor,
        gate_id,
        approve=body.approve,
        subject_sha256=body.subject_sha256,
        rationale=body.rationale,
    )
    return {"status": result}
