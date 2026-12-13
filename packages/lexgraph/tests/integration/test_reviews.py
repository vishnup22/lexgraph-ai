"""Attorney reviews (LEX-008) on live PostgreSQL. Workflow outputs come from the MOCKED
``RuleBasedModel``: these tests exercise authorization, version binding, revision and
follow-up mechanics, not any model's judgment."""

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import SecretStr

from lexgraph.common.errors import (
    ApprovalError,
    AuthorizationError,
    InvalidTransitionError,
    PolicyViolationError,
)
from lexgraph.context.model import ContextKind, NewItem
from lexgraph.context.store import MatterContextStore
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import NewUser, SecurityRepository
from lexgraph.workflows.approvals import ApprovalService, invalidate_approvals
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import GateStatus, RunRequest, RunStatus
from lexgraph.workflows.reviews import (
    MAX_REVISIONS,
    ReviewAction,
    ReviewRequest,
    ReviewService,
    TargetType,
    revision_notes,
)

from .test_agents import PASSWORD, RuleBasedModel, run_to_gate, setup

pytestmark = pytest.mark.anyio
Setup = tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]
__all__ = ["setup"]  # the fixture, re-exported for pytest
QUESTION = "Must an agency document its evaluation?"


@dataclass
class World:
    engine: WorkflowEngine
    database: Database
    reviews: ReviewService
    attorney: Actor
    paralegal: Actor
    outsider: Actor
    matter: uuid.UUID
    snapshot_id: int


async def _user(security: SecurityRepository, email: str, role: Role) -> Actor:
    new = NewUser(
        tenant_id="firm-a", email=email, name=email, role=role, password=SecretStr(PASSWORD)
    )
    await security.create_user(None, new)
    return (await security.login(email, PASSWORD))[1]


@pytest.fixture
async def world(setup: Setup) -> World:
    engine, attorney, matter, snapshot_id, _model = setup
    database = engine._store.database
    security = SecurityRepository(database)
    paralegal = await _user(security, "para@a.example", Role.PARALEGAL)
    outsider = await _user(security, "other@a.example", Role.ATTORNEY)
    await security.add_member(attorney, matter, paralegal.user_id)
    approvals = ApprovalService(database, security)
    reviews = ReviewService(database, security, approvals, engine)
    return World(engine, database, reviews, attorney, paralegal, outsider, matter, snapshot_id)


async def _research(
    world: World, workflow_type: str = "research", payload: dict[str, Any] | None = None
) -> uuid.UUID:
    payload = payload or {"question": QUESTION}
    if workflow_type == "assertion_verification":
        payload = {"assertion": "An agency's evaluation must be adequately documented."}
    request = RunRequest(
        matter_id=world.matter,
        workflow_type=workflow_type,
        snapshot_id=world.snapshot_id,
        payload=payload,
    )
    await run_to_gate(world.engine, world.attorney, request)
    runs = await world.engine._store.runs_for_matter("firm-a", world.matter, 1)
    return runs[0].run_id


async def _finding(world: World, run_id: uuid.UUID, index: int) -> str:
    """The full text of an assertion in the run's current report (labels are shortened)."""
    outputs = await world.engine._store.outputs(run_id)
    return str(outputs["report"]["assertions"][index]["text"])


async def _target(world: World, run_id: uuid.UUID, target_id: str) -> Any:
    targets = await world.reviews.targets(world.attorney, run_id)
    return next(t for t in targets if t.target_id == target_id)


async def _review(
    world: World, run_id: uuid.UUID, name: str, action: ReviewAction, **change: Any
) -> Any:
    target = await _target(world, run_id, name)
    fields: dict[str, Any] = {
        "matter_id": world.matter,
        "run_id": run_id,
        "target_type": target.target_type,
        "target_id": target.target_id,
        "target_sha256": target.sha256,
        "action": action,
        "comment": "Reviewed against the record.",
    }
    actor = change.pop("actor", world.attorney)
    return await world.reviews.submit(actor, ReviewRequest(**(fields | change)))


async def _audit(database: Database, action: str) -> int:
    async with database.transaction() as conn:
        row = await (
            await conn.execute("SELECT count(*) AS n FROM audit_log WHERE action = %s", (action,))
        ).fetchone()
    return int(row["n"]) if row else 0


async def test_report_decisions_are_gate_decisions_bound_to_the_hash(world: World) -> None:
    run_id = await _research(world)
    targets = await world.reviews.targets(world.attorney, run_id)
    kinds = [t.target_type for t in targets]
    assert kinds[:3] == [TargetType.REPORT, TargetType.ASSERTION, TargetType.ASSERTION]
    assert TargetType.EVIDENCE in kinds
    gate = (await world.engine._store.gates(run_id))[0]
    assert targets[0].sha256 == gate["subject_sha256"]

    with pytest.raises(ApprovalError, match="changed since it was shown"):
        await _review(world, run_id, "report", ReviewAction.APPROVE, target_sha256="0" * 64)
    with pytest.raises(AuthorizationError):  # a paralegal never decides
        await _review(world, run_id, "report", ReviewAction.APPROVE, actor=world.paralegal)

    outcome = await _review(world, run_id, "report", ReviewAction.APPROVE)
    assert outcome.gate_status is GateStatus.APPROVED
    assert (await world.engine._store.gates(run_id))[0]["status"] == "approved"
    with pytest.raises(ApprovalError, match="no pending approval gate"):
        await _review(world, run_id, "report", ReviewAction.REJECT)
    listed = await world.reviews.for_run(world.attorney, run_id, 10)
    assert [(r.action, r.current, r.reviewer_email) for r in listed] == [
        (ReviewAction.APPROVE, True, "atty@a.example")
    ]
    assert await _audit(world.database, "review.approve") == 1
    assert await _audit(world.database, "gate.approved") == 1


async def test_members_comment_attorneys_decide_outsiders_are_refused(world: World) -> None:
    run_id = await _research(world)
    await _review(world, run_id, "assertions/0", ReviewAction.COMMENT, actor=world.paralegal)
    with pytest.raises(AuthorizationError):
        await _review(world, run_id, "assertions/0", ReviewAction.APPROVE, actor=world.paralegal)
    with pytest.raises(AuthorizationError):
        await _review(world, run_id, "assertions/0", ReviewAction.COMMENT, actor=world.outsider)
    with pytest.raises(AuthorizationError):
        await world.reviews.for_run(world.outsider, run_id, 10)
    with pytest.raises(AuthorizationError, match="target not found"):
        await _review(world, run_id, "assertions/0", ReviewAction.COMMENT, target_id="x/9")
    other = await world.reviews._security.create_matter(world.attorney, "Other")
    with pytest.raises(AuthorizationError, match="run not found"):  # run of another matter
        await _review(world, run_id, "assertions/0", ReviewAction.COMMENT, matter_id=other)

    outcome = await _review(world, run_id, "assertions/1", ReviewAction.REJECT)
    assert outcome.gate_status is None  # an assertion review never decides the run's gate
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.AWAITING_APPROVAL
    listed = await world.reviews.for_matter(world.attorney, world.matter, 10)
    assert {r.action for r in listed} == {ReviewAction.COMMENT, ReviewAction.REJECT}
    assert all(r.current for r in listed)


async def test_revision_rewinds_to_synthesis_and_shows_the_request(world: World) -> None:
    run_id = await _research(world)
    comment = await _review(world, run_id, "assertions/0", ReviewAction.COMMENT)
    finding = await _finding(world, run_id, 0)
    outcome = await _review(
        world, run_id, "assertions/0", ReviewAction.REQUEST_REVISION, comment="Cite the rule."
    )
    note = {"attorney_request": "Cite the rule.", "finding_as_drafted": finding}
    assert outcome.invalidated_gates == 1
    run = await world.engine.get_run(world.attorney, run_id)
    assert run.status is RunStatus.PENDING
    assert run.next_step == world.engine.step_index(run, "synthesize")
    assert await world.reviews.targets(world.attorney, run_id) == []  # nothing to review now
    pending = ReviewRequest(
        matter_id=world.matter,
        run_id=run_id,
        target_type=TargetType.REPORT,
        target_id="report",
        target_sha256="0" * 64,
        action=ReviewAction.COMMENT,
        comment="Too early.",
    )
    with pytest.raises(InvalidTransitionError, match="no report to review"):
        await world.reviews.submit(world.attorney, pending)
    assert await revision_notes(world.database, run_id) == [note]

    assert await world.engine.run_next() == run_id
    async with world.database.transaction() as conn:
        row = await (
            await conn.execute(
                "SELECT content FROM context_packages WHERE run_id = %s"
                " AND prompt_key = 'synthesizer@2'",
                (run_id,),
            )
        ).fetchone()
    assert row is not None
    assert row["content"]["revision_requests"] == [note]
    reviews = {r.review_id: r for r in await world.reviews.for_run(world.attorney, run_id, 10)}
    stale = reviews[comment.review_id]
    assert not stale.current
    assert stale.invalidated_reason == "the run was revised after this review"
    # The request itself still applies: it is shown to every later draft (review finding 4).
    assert reviews[outcome.review_id].current
    # The new draft is reviewable again, and its gate is a fresh one.
    gates = await world.engine._store.gates(run_id)
    assert [g["status"] for g in gates] == ["invalidated", "pending"]


async def test_revisions_are_bounded_and_need_a_synthesis_step(world: World) -> None:
    run_id = await _research(world)
    target = await _target(world, run_id, "report")
    async with world.database.transaction() as conn:
        step = await (
            await conn.execute(
                "SELECT step_id FROM workflow_steps WHERE run_id = %s AND NOT superseded"
                " ORDER BY step_index DESC LIMIT 1",
                (run_id,),
            )
        ).fetchone()
        assert step is not None
        for _ in range(MAX_REVISIONS):
            await conn.execute(
                "INSERT INTO reviews (review_id, tenant_id, matter_id, run_id, step_id,"
                " target_type, target_id, target_sha256, action, comment, reviewer)"
                " VALUES (%s, 'firm-a', %s, %s, %s, 'report', 'report', %s,"
                " 'request_revision', 'again', %s)",
                (
                    uuid.uuid4(),
                    world.matter,
                    run_id,
                    step["step_id"],
                    target.sha256,
                    world.attorney.user_id,
                ),
            )
    with pytest.raises(InvalidTransitionError, match="start a new run"):
        await _review(world, run_id, "report", ReviewAction.REQUEST_REVISION)

    checked = await _research(world, "assertion_verification")
    with pytest.raises(InvalidTransitionError, match="no synthesis step"):
        await _review(world, checked, "report", ReviewAction.REQUEST_REVISION)
    with pytest.raises(InvalidTransitionError, match="research reports"):
        await _review(world, checked, "report", ReviewAction.REQUEST_RESEARCH)


async def test_research_request_starts_a_linked_follow_up_run(world: World) -> None:
    run_id = await _research(world)
    outcome = await _review(
        world, run_id, "assertions/0", ReviewAction.REQUEST_RESEARCH, comment="Find GAO cases."
    )
    follow_up = await world.engine.get_run(world.attorney, outcome.follow_up_run_id)
    assert follow_up.status is RunStatus.PENDING
    assert follow_up.snapshot_id == world.snapshot_id
    # The finding (model output) is never written into the question (review finding 1).
    assert follow_up.input["question"] == (
        f"{QUESTION}\n\nAttorney follow-up request: Find GAO cases."
    )
    listed = await world.reviews.for_run(world.attorney, run_id, 10)
    assert listed[0].follow_up_run_id == follow_up.run_id
    assert await _audit(world.database, "review.request_research") == 1

    before = len(await world.engine._store.runs_for_matter("firm-a", world.matter, 50))
    with pytest.raises(PolicyViolationError, match="shorten the request"):
        await _review(world, run_id, "report", ReviewAction.REQUEST_RESEARCH, comment="x" * 4000)
    with pytest.raises(ApprovalError):  # stale hash: neither the run nor the review is written
        await _review(
            world, run_id, "report", ReviewAction.REQUEST_RESEARCH, target_sha256="0" * 64
        )
    after = len(await world.engine._store.runs_for_matter("firm-a", world.matter, 50))
    assert after == before
    assert await _audit(world.database, "review.request_research") == 1


async def test_changed_matter_context_invalidates_reviews_and_blocks_decisions(
    world: World,
) -> None:
    run_id = await _research(world)
    await _review(world, run_id, "assertions/0", ReviewAction.APPROVE)
    async with world.database.transaction() as conn:
        assert await invalidate_approvals(conn, [run_id]) == 1
    listed = await world.reviews.for_run(world.attorney, run_id, 10)
    assert [(r.current, r.invalidated_reason) for r in listed] == [
        (False, "matter context the run used has changed")
    ]
    with pytest.raises(ApprovalError, match="can no longer be approved"):
        await _review(world, run_id, "assertions/0", ReviewAction.APPROVE)
    await _review(world, run_id, "assertions/0", ReviewAction.COMMENT)  # still allowed


async def test_comments_on_context_items_and_ontology_relations(world: World) -> None:
    store = MatterContextStore(world.database, SecurityRepository(world.database))
    item = await store.add_item(
        world.attorney,
        world.matter,
        NewItem(kind=ContextKind.FACT, subject="evaluation", text="No notes were kept."),
    )
    base = {
        "matter_id": world.matter,
        "target_type": TargetType.CONTEXT_ITEM,
        "target_id": str(item.item_id),
        "target_sha256": item.content_sha256,
        "action": ReviewAction.COMMENT,
        "comment": "Confirm with the client.",
    }
    outcome = await world.reviews.submit(world.paralegal, ReviewRequest(**base))
    with pytest.raises(ApprovalError, match="changed since it was shown"):
        await world.reviews.submit(
            world.paralegal, ReviewRequest(**(base | {"target_sha256": "1" * 64}))
        )
    with pytest.raises(InvalidTransitionError, match="their own review endpoints"):
        await world.reviews.submit(
            world.attorney, ReviewRequest(**(base | {"action": ReviewAction.APPROVE}))
        )
    edge = base | {"target_type": TargetType.ONTOLOGY_ITEM, "target_id": "edge-missing"}
    with pytest.raises(AuthorizationError, match="target not found"):
        await world.reviews.submit(world.attorney, ReviewRequest(**edge))
    listed = await world.reviews.for_matter(world.attorney, world.matter, 10)
    assert [(r.review_id, r.current) for r in listed] == [(outcome.review_id, True)]


async def test_a_follow_up_run_is_not_kept_without_its_review(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report is revised between the first check and the run's own transaction: the
    re-check inside that transaction refuses, so neither the run nor the review is kept."""
    run_id = await _research(world)
    start = world.engine.start

    async def revised_first(*args: Any, **kwargs: Any) -> uuid.UUID:
        async with world.database.transaction() as conn:
            await conn.execute(
                "UPDATE workflow_steps SET superseded = true WHERE run_id = %s", (run_id,)
            )
        return await start(*args, **kwargs)

    monkeypatch.setattr(world.engine, "start", revised_first)
    before = len(await world.engine._store.runs_for_matter("firm-a", world.matter, 50))
    with pytest.raises(InvalidTransitionError, match="no report to review"):
        await _review(world, run_id, "report", ReviewAction.REQUEST_RESEARCH)
    after = len(await world.engine._store.runs_for_matter("firm-a", world.matter, 50))
    assert after == before
    assert await _audit(world.database, "review.request_research") == 0
    assert await _audit(world.database, "workflow.start") == before


async def test_only_attorneys_redirect_and_a_cancelled_run_is_not_revised(world: World) -> None:
    run_id = await _research(world)
    for action in (ReviewAction.REQUEST_REVISION, ReviewAction.REQUEST_RESEARCH):
        with pytest.raises(AuthorizationError):
            await _review(world, run_id, "report", action, actor=world.paralegal)
    await world.engine.cancel(world.attorney, run_id)
    with pytest.raises(InvalidTransitionError, match="cancelled"):
        await _review(world, run_id, "report", ReviewAction.REQUEST_REVISION)


async def test_a_decision_racing_a_revision_never_deadlocks(world: World) -> None:
    """Both take the run row first (review finding 2): each completes or is refused with a
    domain error, never a database deadlock."""
    run_id = await _research(world)
    results = await asyncio.gather(
        _review(world, run_id, "report", ReviewAction.APPROVE),
        _review(world, run_id, "report", ReviewAction.REQUEST_REVISION),
        return_exceptions=True,
    )
    refused = (ApprovalError, InvalidTransitionError)
    assert all(not isinstance(r, Exception) or isinstance(r, refused) for r in results), results
    assert not all(isinstance(r, Exception) for r in results)


async def test_a_revision_with_no_evidence_is_reported_unaddressed(world: World) -> None:
    payload = {"question": QUESTION, "filters": {"tribunals": ["No such tribunal"]}}
    run_id = await _research(world, payload=payload)
    await _review(world, run_id, "report", ReviewAction.REQUEST_REVISION, comment="Look again.")
    assert await world.engine.run_next() == run_id
    outputs = await world.engine._store.outputs(run_id)
    assert (
        "Revision request not addressed (no evidence): Look again."
        in (outputs["report"]["unanswered"])
    )
