"""Live PostgreSQL tests for the workflow engine and approval gates (WP07, WP11).

Steps here are deterministic test steps; no model is called."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from lexgraph.common.errors import (
    ApprovalError,
    AuthorizationError,
    BudgetExceededError,
    InvalidTransitionError,
    PolicyViolationError,
)
from lexgraph.documents.builder import SourceDocument
from lexgraph.gateway.gateway import ModelCallRecord
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import NewUser, SecurityRepository
from lexgraph.workflows.approvals import ApprovalService
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import (
    MAX_RUN_CALLS,
    BudgetLimits,
    ContextPackage,
    GateStatus,
    RunRequest,
    RunStatus,
    StepContext,
    StepSpec,
    WorkflowDefinition,
)
from lexgraph.workflows.store import WorkflowStore

pytestmark = pytest.mark.anyio
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential


class Topic(BaseModel):
    topic: str


class Count(BaseModel):
    n: int


@dataclass
class Behaviour:
    failures_left: int = 0
    exhaust_budget: bool = False
    charge_second: bool = False  # the second step also makes a model call
    unstorable: bool = False  # the second step's output contains a NUL character
    call_error: str | None = None  # recorded with the second step's model call
    # Called inside the second step (e.g. to revoke the creator's access mid-step), then the
    # step reaches a retrieval/model boundary (``checkpoint``) unless ``checkpoint`` is False.
    during_second: Callable[[], Awaitable[None]] | None = None
    checkpoint: bool = True


class Note(BaseModel):
    text: str


def _call() -> ModelCallRecord:
    return ModelCallRecord(
        prompt_key="demo@1",
        prompt_hash="h",
        role="synthesizer",
        model_id="test-double",
        input_sha256="i",
        output_sha256="o",
        input_tokens=10,
        output_tokens=2,
        latency_ms=1,
        attempts=1,
        valid=True,
        error=None,
        created_at=datetime.now(UTC),
    )


def definition(behaviour: Behaviour) -> WorkflowDefinition:
    async def first(ctx: StepContext) -> Count:
        ctx.record(ContextPackage(prompt_key="demo@1", evidence_ids=("e#p1",), content={"t": 1}))
        ctx.budget.charge(_call())
        return Count(n=len(ctx.input["topic"]))

    async def second(ctx: StepContext) -> Count | Note:
        if behaviour.charge_second:
            ctx.budget.charge(_call().model_copy(update={"error": behaviour.call_error}))
        if behaviour.unstorable:
            return Note(text="a\x00b")
        if behaviour.during_second is not None:
            await behaviour.during_second()
            if behaviour.checkpoint:
                await ctx.checkpoint()
        if behaviour.exhaust_budget:
            raise BudgetExceededError("model call budget exhausted")
        if behaviour.failures_left:
            behaviour.failures_left -= 1
            raise RuntimeError("transient failure")
        return Count(n=ctx.output("first", Count).n + 1)

    async def third(ctx: StepContext) -> Count:
        return Count(n=ctx.output("second", Count).n * 10)

    return WorkflowDefinition(
        "demo",
        1,
        Topic,
        [
            StepSpec("first", first),
            StepSpec("second", second, gate="attorney_review"),
            StepSpec("third", third),
        ],
    )


@dataclass
class World:
    db: Database
    engine: WorkflowEngine
    approvals: ApprovalService
    behaviour: Behaviour
    attorney: Actor
    paralegal: Actor
    outsider: Actor
    matter: uuid.UUID
    snapshot_id: int
    make_engine: Callable[[str], WorkflowEngine]

    async def start(self) -> uuid.UUID:
        request = RunRequest(
            matter_id=self.matter,
            workflow_type="demo",
            payload={"topic": "abcd"},
            snapshot_id=self.snapshot_id,
        )
        return await self.engine.start(self.paralegal, request)

    async def gate(self, run_id: uuid.UUID) -> dict[str, object]:
        async with self.db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT * FROM approval_gates WHERE run_id = %s"
                    " ORDER BY created_at DESC LIMIT 1",
                    (run_id,),
                )
            ).fetchone()
        assert row is not None
        return dict(row)


@pytest.fixture
async def world(
    database: Database, alpha_text: str, make_source: Callable[..., SourceDocument]
) -> World:
    security = SecurityRepository(database)
    actors = {}
    for tenant, email, role in [
        ("firm-a", "atty@a.example", Role.ATTORNEY),
        ("firm-a", "para@a.example", Role.PARALEGAL),
        ("firm-b", "atty@b.example", Role.ATTORNEY),
    ]:
        if email.endswith("a.example") and "firm-a" not in actors:
            await security.create_tenant("firm-a", "A")
            actors["firm-a"] = None
        if tenant == "firm-b":
            await security.create_tenant("firm-b", "B")
        await security.create_user(
            None,
            NewUser(
                tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)
            ),
        )
        actors[email] = (await security.login(email, PASSWORD))[1]
    paralegal, attorney = actors["para@a.example"], actors["atty@a.example"]
    matter = await security.create_matter(paralegal, "Synthetic matter")
    await security.add_member(paralegal, matter, attorney.user_id)
    outcome = normalize_source(make_source(alpha_text))
    assert isinstance(outcome, AcceptedDocument)
    await CorpusRepository(database).store_accepted(outcome)
    snapshot = await SnapshotRepository(database).create("wf", [outcome.version.version_id])
    behaviour = Behaviour()
    store = WorkflowStore(database)

    def make_engine(worker: str) -> WorkflowEngine:
        return WorkflowEngine(store, security, {"demo": definition(behaviour)}, worker_id=worker)

    return World(
        database,
        make_engine("w1"),
        ApprovalService(database, security),
        behaviour,
        attorney,
        paralegal,
        actors["atty@b.example"],
        matter,
        snapshot.snapshot_id,
        make_engine,
    )


async def test_gate_blocks_until_attorney_approves(world: World) -> None:
    run_id = await world.start()
    assert await world.engine.run_next() == run_id
    run = await world.engine.get_run(world.paralegal, run_id)
    assert (run.status, run.next_step) == (RunStatus.AWAITING_APPROVAL, 2)
    assert await world.engine.run_next() is None  # nothing runnable while awaiting approval
    gate = await world.gate(run_id)
    gate_id, digest = gate["gate_id"], str(gate["subject_sha256"])
    assert isinstance(gate_id, uuid.UUID)

    with pytest.raises(AuthorizationError):
        await world.approvals.decide(
            world.paralegal, gate_id, approve=True, subject_sha256=digest, rationale="ok"
        )
    with pytest.raises(AuthorizationError):
        await world.approvals.decide(
            world.outsider, gate_id, approve=True, subject_sha256=digest, rationale="ok"
        )
    with pytest.raises(ApprovalError, match="changed"):
        await world.approvals.decide(
            world.attorney, gate_id, approve=True, subject_sha256="0" * 64, rationale="ok"
        )
    with pytest.raises(ApprovalError, match="rationale"):
        await world.approvals.decide(
            world.attorney, gate_id, approve=True, subject_sha256=digest, rationale=" "
        )
    status = await world.approvals.decide(
        world.attorney, gate_id, approve=True, subject_sha256=digest, rationale="Reviewed."
    )
    assert status is GateStatus.APPROVED
    with pytest.raises(ApprovalError, match="not pending"):
        await world.approvals.decide(
            world.attorney, gate_id, approve=True, subject_sha256=digest, rationale="again"
        )

    await world.engine.run_next()
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.COMPLETED
    async with world.db.transaction() as conn:
        steps = await (
            await conn.execute(
                "SELECT step_name, output FROM workflow_steps WHERE run_id = %s"
                " ORDER BY step_index",
                (run_id,),
            )
        ).fetchall()
        calls = await (
            await conn.execute("SELECT count(*) AS n FROM model_calls WHERE run_id = %s", (run_id,))
        ).fetchone()
    assert [(s["step_name"], s["output"]["n"]) for s in steps] == [
        ("first", 4),
        ("second", 5),
        ("third", 50),
    ]
    assert calls is not None
    assert calls["n"] == 1
    assert run.budget["calls"] == 1
    with pytest.raises(psycopg.errors.IntegrityConstraintViolation):
        async with world.db.transaction() as conn:
            await conn.execute("UPDATE context_packages SET prompt_key = 'x'")


async def test_rejection_and_rewind_invalidate_dependent_gates(world: World) -> None:
    run_id = await world.start()
    await world.engine.run_next()
    gate = await world.gate(run_id)
    await world.approvals.decide(
        world.attorney,
        gate["gate_id"],
        approve=True,  # type: ignore[arg-type]
        subject_sha256=str(gate["subject_sha256"]),
        rationale="ok",
    )
    await world.engine.run_next()
    with pytest.raises(InvalidTransitionError, match="completed step"):
        await world.approvals.rewind(world.paralegal, run_id, 3)
    assert await world.approvals.rewind(world.paralegal, run_id, 1) == 1
    assert (await world.gate(run_id))["status"] == "invalidated"
    await world.engine.run_next()
    new_gate = await world.gate(run_id)
    assert new_gate["status"] == "pending"
    await world.approvals.decide(
        world.attorney,
        new_gate["gate_id"],
        approve=False,  # type: ignore[arg-type]
        subject_sha256=str(new_gate["subject_sha256"]),
        rationale="Unsupported conclusion.",
    )
    run = await world.engine.get_run(world.paralegal, run_id)
    assert run.status is RunStatus.REJECTED
    assert await world.engine.run_next() is None


async def test_bounded_retries_and_budget(world: World) -> None:
    world.behaviour.failures_left = 1
    run_id = await world.start()
    await world.engine.run_next()  # first ok, second fails once
    run = await world.engine.get_run(world.paralegal, run_id)
    assert (run.status, run.step_attempts) == (RunStatus.PENDING, 1)
    assert run.error is not None
    assert "transient failure" in run.error
    await world.engine.run_next()  # retry succeeds and reaches the gate
    assert (
        await world.engine.get_run(world.paralegal, run_id)
    ).status is RunStatus.AWAITING_APPROVAL

    world.behaviour.failures_left = 5
    failing = await world.start()
    await world.engine.run_next()
    await world.engine.run_next()
    run = await world.engine.get_run(world.paralegal, failing)
    assert (run.status, run.step_attempts) == (RunStatus.FAILED, 2)

    world.behaviour.failures_left, world.behaviour.exhaust_budget = 0, True
    exhausted = await world.start()
    await world.engine.run_next()
    run = await world.engine.get_run(world.paralegal, exhausted)
    assert run.status is RunStatus.FAILED
    assert run.step_attempts == 1  # never retried


async def test_cancel_isolation_and_unknown_type(world: World) -> None:
    run_id = await world.start()
    with pytest.raises(AuthorizationError):
        await world.engine.get_run(world.outsider, run_id)
    with pytest.raises(AuthorizationError):
        await world.engine.cancel(world.outsider, run_id)
    await world.engine.cancel(world.paralegal, run_id)
    assert (await world.engine.get_run(world.paralegal, run_id)).status is RunStatus.CANCELLED
    assert await world.engine.run_next() is None
    with pytest.raises(InvalidTransitionError, match="already"):
        await world.engine.cancel(world.paralegal, run_id)
    with pytest.raises(InvalidTransitionError, match="unknown workflow"):
        await world.engine.start(
            world.paralegal,
            RunRequest(
                matter_id=world.matter,
                workflow_type="nope",
                payload={},
                snapshot_id=world.snapshot_id,
            ),
        )


async def test_concurrent_workers_and_lost_leases(world: World) -> None:
    runs = [await world.start(), await world.start()]
    claimed = await asyncio.gather(
        world.make_engine("a").run_next(), world.make_engine("b").run_next()
    )
    assert sorted(claimed) == sorted(runs)  # SKIP LOCKED: each worker took a different run

    store = WorkflowStore(world.db)
    third = await world.start()
    stale = await store.claim("crashed-worker", timedelta(seconds=-1))  # lease already expired
    assert stale is not None
    assert stale.run_id == third
    assert await world.make_engine("rescuer").run_next() == third  # resumed by another worker
    assert await store.renew(third, "crashed-worker", timedelta(minutes=1)) is None


async def test_rewind_rejects_unknown_and_cancelled_runs(world: World) -> None:
    with pytest.raises(AuthorizationError, match="not found"):
        await world.approvals.rewind(world.paralegal, uuid.uuid4(), 0)
    run_id = await world.start()
    await world.engine.cancel(world.paralegal, run_id)
    with pytest.raises(InvalidTransitionError, match="cancelled"):
        await world.approvals.rewind(world.paralegal, run_id, 0)


async def test_run_fails_when_its_definition_version_is_gone(world: World) -> None:
    run_id = await world.start()
    newer = replace(definition(world.behaviour), version=99)
    engine = WorkflowEngine(
        WorkflowStore(world.db), SecurityRepository(world.db), {"demo": newer}, worker_id="w9"
    )
    assert await engine.run_next() == run_id
    run = await engine.get_run(world.paralegal, run_id)
    assert run.status is RunStatus.FAILED
    assert "version is not available" in (run.error or "")


async def test_definition_requires_unique_non_empty_steps() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        replace(definition(Behaviour()), steps=())


async def _run_state(world: World, run_id: uuid.UUID) -> tuple[dict[str, object], int]:
    async with world.db.transaction() as conn:
        run = await (
            await conn.execute(
                "SELECT status, error, step_attempts FROM workflow_runs WHERE run_id = %s",
                (run_id,),
            )
        ).fetchone()
        denials = await (
            await conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE action = 'security.denied'"
                " AND target = %s",
                (f"workflow_run:{run_id}",),
            )
        ).fetchone()
    assert run is not None
    assert denials is not None
    return dict(run), int(denials["n"])


@pytest.mark.parametrize("checkpoint", [True, False])
async def test_revocation_during_a_step_stops_the_run(world: World, checkpoint: bool) -> None:
    """LEX-001 second pass: access revoked while a step runs stops the run at the step's
    next retrieval/model boundary (checkpoint) or, at the latest, before its output is
    stored. The run fails without retry and the refusal is audited."""

    async def revoke() -> None:
        async with world.db.transaction() as conn:
            await conn.execute(
                "DELETE FROM matter_members WHERE matter_id = %s AND user_id = %s",
                (world.matter, world.paralegal.user_id),
            )

    world.behaviour.during_second = revoke
    world.behaviour.checkpoint = checkpoint
    run_id = await world.start()
    assert await world.engine.run_next() == run_id
    run, denials = await _run_state(world, run_id)
    assert run == {
        "status": "failed",
        "error": "run creator is no longer authorized for this matter",
        "step_attempts": 0,  # not a retryable step failure
    }
    assert denials == 1
    assert list(await WorkflowStore(world.db).outputs(run_id)) == ["first"]
    assert await world.engine.run_next() is None


async def test_deployment_budget_ceiling(world: World) -> None:
    """LEX-001 second pass: a request cannot exceed the deployment's ceiling (refused, never
    clamped); an unspecified budget is the default capped at the ceiling."""
    ceiling = BudgetLimits(max_calls=5, max_input_tokens=1000, max_output_tokens=100)
    engine = WorkflowEngine(
        WorkflowStore(world.db),
        SecurityRepository(world.db),
        {"demo": definition(world.behaviour)},
        worker_id="w-ceiling",
        ceiling=ceiling,
    )
    request = RunRequest(
        matter_id=world.matter,
        workflow_type="demo",
        payload={"topic": "abcd"},
        snapshot_id=world.snapshot_id,
    )
    for over in ({"max_calls": 6}, {"max_input_tokens": 1001}, {"max_output_tokens": 101}):
        too_much = request.model_copy(update={"limits": ceiling.model_copy(update=over)})
        with pytest.raises(PolicyViolationError, match="exceeds the deployment limit"):
            await engine.start(world.paralegal, too_much)
    default_run = await engine.start(world.paralegal, request)
    within = request.model_copy(
        update={"limits": BudgetLimits(max_calls=4, max_input_tokens=9, max_output_tokens=9)}
    )
    explicit_run = await engine.start(world.paralegal, within)
    budgets = {
        run_id: (await engine.get_run(world.paralegal, run_id)).budget
        for run_id in (default_run, explicit_run)
    }
    assert {k: budgets[default_run][k] for k in BudgetLimits.model_fields} == ceiling.model_dump()
    assert budgets[explicit_run]["max_calls"] == 4
    with pytest.raises(ValidationError):
        BudgetLimits(max_calls=MAX_RUN_CALLS + 1)  # the hard ceiling still applies


async def _calls(world: World, run_id: uuid.UUID) -> int:
    async with world.db.transaction() as conn:
        row = await (
            await conn.execute("SELECT count(*) AS n FROM model_calls WHERE run_id = %s", (run_id,))
        ).fetchone()
    assert row is not None
    return int(row["n"])


async def test_a_failed_attempt_keeps_the_model_calls_it_made(world: World) -> None:
    """LEX-012 regression: a retry forgot the calls the failed attempt had charged, so it
    could spend them again, and the audit trail did not show them."""
    world.behaviour.failures_left = 1
    world.behaviour.charge_second = True
    run_id = await world.start()
    await world.engine.run_next()
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.PENDING
    assert run.budget["calls"] == 2  # the first step's and the failed attempt's
    assert await _calls(world, run_id) == 2
    await world.engine.run_next()
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.AWAITING_APPROVAL
    assert run.budget["calls"] == 3
    assert await _calls(world, run_id) == 3


async def test_an_output_that_cannot_be_stored_fails_after_bounded_retries(world: World) -> None:
    """LEX-012 regression: PostgreSQL cannot store a NUL. The failure was raised outside the
    attempt accounting, so the run was reclaimed and repeated for ever."""
    world.behaviour.unstorable = True
    run_id = await world.start()
    await world.engine.run_next()
    assert (await world.engine.get_run(world.attorney, run_id)).status is RunStatus.PENDING
    await world.engine.run_next()
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.FAILED
    assert run.error == "second: text contains a NUL character"


async def test_an_unstorable_call_record_does_not_lose_the_attempt(world: World) -> None:
    """LEX-012 review: recording the failed attempt failed on the same NUL, so the attempt was
    not counted and the run was repeated for ever."""
    world.behaviour.charge_second = True
    world.behaviour.call_error = "bad \x00 answer"
    world.behaviour.failures_left = 2
    run_id = await world.start()
    await world.engine.run_next()
    await world.engine.run_next()
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.FAILED
    assert run.budget["calls"] == 3
    assert await _calls(world, run_id) == 3
