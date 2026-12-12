"""Workflow definitions and the per-step execution context.

A workflow is a fixed, ordered list of steps; there is no dynamic delegation, recursion or
unbounded looping. Each step reads earlier step outputs, may call models through the
gateway under the run's persisted budget, records the context packages it showed to
models, and returns a typed output. A step may declare a human approval gate: the run then
stops until an attorney approves that exact output.
"""

import asyncio
import contextlib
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


# Hard ceilings on what any run may request; a request above them is rejected, not clamped.
MAX_RUN_CALLS = 1000
MAX_RUN_INPUT_TOKENS = 2_000_000
MAX_RUN_OUTPUT_TOKENS = 400_000


class BudgetLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_calls: int = Field(default=60, ge=1, le=MAX_RUN_CALLS)
    max_input_tokens: int = Field(default=1_500_000, ge=1, le=MAX_RUN_INPUT_TOKENS)
    max_output_tokens: int = Field(default=200_000, ge=1, le=MAX_RUN_OUTPUT_TOKENS)


# The absolute ceiling: no deployment configuration or request can exceed it.
HARD_CEILING = BudgetLimits(
    max_calls=MAX_RUN_CALLS,
    max_input_tokens=MAX_RUN_INPUT_TOKENS,
    max_output_tokens=MAX_RUN_OUTPUT_TOKENS,
)


class RunRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    matter_id: uuid.UUID
    workflow_type: str = Field(min_length=1, max_length=100)
    payload: dict[str, Any]
    snapshot_id: int
    limits: BudgetLimits | None = None  # None: the default budget, within the ceiling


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
    # Re-checks that the run's creator may still run workflows on the matter and that the
    # run was not cancelled; raises AuthorizationError or RunCancelledError. Steps call
    # ``checkpoint`` before every retrieval, evidence load and model call, and ``guarded``
    # re-checks during a model call, so revocation or cancellation stops a run promptly.
    authorize: Callable[[], Awaitable[None]]
    packages: list[ContextPackage] = field(default_factory=list)

    async def checkpoint(self) -> None:
        """Raises AuthorizationError if access was revoked, RunCancelledError if the run was
        cancelled: called before every retrieval, evidence load and model call."""
        await self.authorize()

    async def guarded[T](self, operation: Awaitable[T], poll_seconds: float = 2.0) -> T:
        """Await ``operation`` (a model call) while re-checking the run every
        ``poll_seconds``: on revocation or cancellation the in-flight call is cancelled
        (its connection closed) instead of being awaited to completion (LEX-006)."""
        task = asyncio.ensure_future(operation)
        try:
            while True:
                done, _pending = await asyncio.wait({task}, timeout=poll_seconds)
                if done:
                    return task.result()
                await self.checkpoint()
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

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
    # Checks validated input before the run, and so its input, is persisted (e.g. the data
    # classification of an upload). Raises to refuse the run.
    admit: Callable[[BaseModel], None] | None = None
    # Earlier versions whose runs may still be pending: resumed with their own steps.
    previous: Sequence["WorkflowDefinition"] = ()

    def for_version(self, version: int) -> "WorkflowDefinition | None":
        if version == self.version:
            return self
        return next((d for d in self.previous if d.version == version), None)

    def __post_init__(self) -> None:
        names = [s.name for s in self.steps]
        if not names or len(set(names)) != len(names):
            raise ValueError(f"{self.workflow_type}: steps must be non-empty and uniquely named")
