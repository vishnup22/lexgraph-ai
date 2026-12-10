"""Workflow definitions and the per-step execution context.

A workflow is a fixed, ordered list of steps; there is no dynamic delegation, recursion or
unbounded looping. Each step reads earlier step outputs, may call models through the
gateway under the run's persisted budget, records the context packages it showed to
models, and returns a typed output. A step may declare a human approval gate: the run then
stops until an attorney approves that exact output.
"""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.hashing import sha256_json
from lexgraph.gateway.gateway import Budget


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = frozenset(
    {RunStatus.COMPLETED, RunStatus.REJECTED, RunStatus.FAILED, RunStatus.CANCELLED}
)


class GateStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    INVALIDATED = "invalidated"


class BudgetLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_calls: int = Field(default=60, ge=1, le=1000)
    max_input_tokens: int = Field(default=1_500_000, ge=1)
    max_output_tokens: int = Field(default=200_000, ge=1)


class RunRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    matter_id: uuid.UUID
    workflow_type: str = Field(min_length=1, max_length=100)
    payload: dict[str, Any]
    snapshot_id: int
    limits: BudgetLimits = BudgetLimits()


class ContextPackage(BaseModel):
    """Exactly what one model call was shown. Its id is the hash of its content."""

    model_config = ConfigDict(frozen=True)

    prompt_key: str
    evidence_ids: tuple[str, ...]
    content: dict[str, Any]

    @property
    def package_id(self) -> str:
        return sha256_json(self.model_dump(mode="json"))[:32]


@dataclass(slots=True)
class StepContext:
    run_id: uuid.UUID
    tenant_id: str
    matter_id: uuid.UUID
    snapshot_id: int
    input: dict[str, Any]
    outputs: dict[str, Any]
    budget: Budget
    packages: list[ContextPackage] = field(default_factory=list)

    def output[T: BaseModel](self, step_name: str, model: type[T]) -> T:
        """A completed earlier step's output, re-validated against its model."""
        return model.model_validate(self.outputs[step_name])

    def record(self, package: ContextPackage) -> None:
        self.packages.append(package)


StepFunction = Callable[[StepContext], Awaitable[BaseModel]]


@dataclass(frozen=True, slots=True)
class StepResult:
    index: int
    name: str
    output: dict[str, Any]
    context: StepContext
    gate: str | None
    final: bool


@dataclass(frozen=True, slots=True)
class StepSpec:
    name: str
    run: StepFunction
    gate: str | None = None  # gate type; the run stops for approval of this step's output
    max_attempts: int = 2


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    workflow_type: str
    version: int
    input_model: type[BaseModel]
    steps: Sequence[StepSpec]

    def __post_init__(self) -> None:
        names = [s.name for s in self.steps]
        if not names or len(set(names)) != len(names):
            raise ValueError(f"{self.workflow_type}: steps must be non-empty and uniquely named")
