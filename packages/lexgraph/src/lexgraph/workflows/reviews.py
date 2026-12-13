"""Attorney reviews (LEX-008): approve, reject, request a revision, request more research, or
comment, on a report, one of its assertions, one of its evidence passages, an ontology
relationship or a matter context item.

* A review names the SHA-256 of the exact artifact the reviewer saw; a review of anything
  else is refused. Run targets are also bound to the step row they were made on, so a
  revision (which supersedes that row) invalidates them even if the new text is identical.
* Only attorneys who are members of the matter decide; any matter member may comment.
* Whether a review still applies is derived when it is read, never stored: an invalidated
  review never counts as approval.
* Report approvals and rejections are the run's approval-gate decisions (one code path).
  A revision request rewinds the run to synthesis, whose next draft is shown the request;
  a research request starts a linked follow-up run carrying the reviewer's note.
* Ontology relationships and context items are approved through their own hash-bound
  review flows; here they can only be commented on.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lexgraph.common.errors import (
    ApprovalError,
    AuthorizationError,
    InvalidTransitionError,
    PolicyViolationError,
)
from lexgraph.common.hashing import sha256_json
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository
from lexgraph.workflows.approvals import ApprovalService, ReviewRecord, insert_review
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import GateStatus, RunRequest
from lexgraph.workflows.store import RunRecord, WorkflowStore

MAX_COMMENT_CHARS = 4000
MAX_REVISIONS = 5  # revision requests per run; beyond that, start a new run
MAX_LABEL_CHARS = 200
REVISION_STEP = "synthesize"


class TargetType(StrEnum):
    REPORT = "report"
    ASSERTION = "assertion"
    EVIDENCE = "evidence"
    ONTOLOGY_ITEM = "ontology_item"
    CONTEXT_ITEM = "context_item"


class ReviewAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_REVISION = "request_revision"
    REQUEST_RESEARCH = "request_research"
    COMMENT = "comment"


RUN_TARGETS = frozenset({TargetType.REPORT, TargetType.ASSERTION, TargetType.EVIDENCE})
# Actions that change what happens next; evidence can be approved or rejected, not revised.
_REDIRECTS = frozenset({ReviewAction.REQUEST_REVISION, ReviewAction.REQUEST_RESEARCH})
_REDIRECTABLE = frozenset({TargetType.REPORT, TargetType.ASSERTION})


class ReviewRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    matter_id: uuid.UUID
    run_id: uuid.UUID | None = None
    target_type: TargetType
    target_id: str = Field(min_length=1, max_length=400)
    target_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: ReviewAction
    comment: str = Field(min_length=1, max_length=MAX_COMMENT_CHARS)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.target_type in RUN_TARGETS) != (self.run_id is not None):
            raise ValueError("run_id is required for report, assertion and evidence targets only")
        if not self.comment.strip():
            raise ValueError("comment must not be blank")
        if "\x00" in self.comment or "\x00" in self.target_id:
            raise ValueError("NUL characters are not allowed")
        if self.action in _REDIRECTS and self.target_type not in _REDIRECTABLE:
            raise ValueError(f"{self.action} applies to a report or an assertion")
        return self


class ReviewTarget(BaseModel):
    """Something in a report an attorney can review, with the hash a review must name."""

    target_type: TargetType
    target_id: str
    sha256: str
    label: str  # a display label only; the report holds the full text


class ReviewOutcome(BaseModel):
    review_id: uuid.UUID
    action: ReviewAction
    gate_status: GateStatus | None = None
    follow_up_run_id: uuid.UUID | None = None
    invalidated_gates: int | None = None


class ReviewView(BaseModel):
    review_id: uuid.UUID
    matter_id: uuid.UUID
    run_id: uuid.UUID | None
    target_type: TargetType
    target_id: str
    target_sha256: str
    action: ReviewAction
    comment: str
    reviewer: uuid.UUID
    reviewer_email: str
    follow_up_run_id: uuid.UUID | None
    created_at: datetime
    current: bool
    invalidated_reason: str | None


def _label(text: object, fallback: str) -> str:
    return text[:MAX_LABEL_CHARS] if isinstance(text, str) and text else fallback


def _quotes(assertion: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        quote
        for key in ("support", "verifier_quotes")
        for quote in assertion.get(key) or []
        if isinstance(quote, dict) and isinstance(quote.get("evidence_id"), str)
    ]


def review_targets(report: dict[str, Any]) -> list[ReviewTarget]:
    """The report, each assertion, and each cited evidence passage (hashed over every
    quotation the report takes from it), in report order."""
    targets = [ReviewTarget(target_type=TargetType.REPORT, target_id="report",
                            sha256=sha256_json(report), label="Report")]  # fmt: skip
    assertions = report.get("assertions")
    if not isinstance(assertions, list):
        return targets
    evidence: dict[str, list[dict[str, Any]]] = {}
    for index, assertion in enumerate(assertions):
        if not isinstance(assertion, dict):
            continue
        targets.append(
            ReviewTarget(
                target_type=TargetType.ASSERTION,
                target_id=f"assertions/{index}",
                sha256=sha256_json(assertion),
                label=_label(assertion.get("text"), f"Assertion {index + 1}"),
            )
        )
        for quote in _quotes(assertion):
            evidence.setdefault(quote["evidence_id"], []).append(quote)
    for evidence_id, quotes in evidence.items():
        unique = {sha256_json(q): q for q in quotes}
        digest = sha256_json([unique[key] for key in sorted(unique)])
        targets.append(
            ReviewTarget(
                target_type=TargetType.EVIDENCE,
                target_id=evidence_id,
                sha256=digest,
                label=evidence_id,
            )
        )
    return targets


async def _current_report(conn: Connection, run_id: uuid.UUID) -> dict[str, Any] | None:
    """The run's current gated report step (step row, output, latest gate), if any."""
    return await (
        await conn.execute(
            "SELECT s.step_id, s.output, g.gate_id, g.status AS gate_status,"
            " r.approvals_invalidated FROM approval_gates g"
            " JOIN workflow_steps s ON s.run_id = g.run_id AND s.step_index = g.step_index"
            "  AND NOT s.superseded"
            " JOIN workflow_runs r ON r.run_id = g.run_id"
            " WHERE g.run_id = %s ORDER BY g.created_at DESC LIMIT 1",
            (run_id,),
        )
    ).fetchone()


def _matching(
    report: dict[str, Any] | None, request: ReviewRequest
) -> tuple[dict[str, Any], ReviewTarget]:
    """The current target the request names; refused if the reviewer saw something else."""
    if report is None:
        raise InvalidTransitionError("the run has no report to review")
    target = next(
        (
            t
            for t in review_targets(report["output"])
            if t.target_type == request.target_type and t.target_id == request.target_id
        ),
        None,
    )
    if target is None:
        raise AuthorizationError("review target not found")
    if target.sha256 != request.target_sha256:
        raise ApprovalError("the artifact changed since it was shown; review it again")
    if request.action is not ReviewAction.COMMENT and report["approvals_invalidated"]:
        raise ApprovalError(
            "matter context this run used has changed; its outputs can no longer be approved"
        )
    return report, target


def _record(request: ReviewRequest, report: dict[str, Any], **extra: Any) -> ReviewRecord:
    return ReviewRecord(
        matter_id=request.matter_id,
        target_type=request.target_type.value,
        target_id=request.target_id,
        target_sha256=request.target_sha256,
        action=request.action.value,
        comment=request.comment,
        run_id=request.run_id,
        step_id=report["step_id"],
        **extra,
    )


_LIST = (
    "SELECT r.review_id, r.matter_id, r.run_id, r.target_type, r.target_id, r.target_sha256,"
    " r.action, r.comment, r.reviewer, u.email AS reviewer_email, r.follow_up_run_id,"
    " r.created_at, CASE"
    # A revision or research request is an action taken, not a judgment of a version: the
    # revision it causes does not make it "no longer apply" (it is shown to every later draft).
    "  WHEN r.action IN ('request_revision', 'request_research') THEN NULL"
    "  WHEN s.superseded THEN 'the run was revised after this review'"
    "  WHEN wr.approvals_invalidated THEN 'matter context the run used has changed'"
    "  WHEN g.status = 'invalidated' THEN 'the approval was invalidated'"
    "  WHEN r.target_type = 'context_item' AND (ci.item_id IS NULL"
    "   OR ci.status IN ('superseded', 'stale') OR ci.content_sha256 <> r.target_sha256)"
    "   THEN 'the context item was superseded or changed'"
    " END AS invalidated_reason"
    " FROM reviews r JOIN users u ON u.user_id = r.reviewer"
    " LEFT JOIN workflow_steps s ON s.step_id = r.step_id"
    " LEFT JOIN workflow_runs wr ON wr.run_id = r.run_id"
    " LEFT JOIN approval_gates g ON g.gate_id = r.gate_id"
    " LEFT JOIN context_items ci ON r.target_type = 'context_item'"
    "  AND ci.item_id::text = r.target_id AND ci.matter_id = r.matter_id"
)


def _view(row: dict[str, Any]) -> ReviewView:
    return ReviewView(**row, current=row["invalidated_reason"] is None)


async def revision_notes(database: Database, run_id: uuid.UUID) -> list[dict[str, str]]:
    """The revision requests made on this run, oldest first, for the next synthesis. The
    attorney's request and the finding it concerns (earlier model output, untrusted) are kept
    in separate fields so the finding can never read as the attorney's instruction."""
    async with database.transaction() as conn:
        rows = await (
            await conn.execute(
                "SELECT r.comment, s.output #>> ARRAY['assertions',"
                " split_part(r.target_id, '/', 2), 'text'] AS assertion"
                " FROM reviews r JOIN workflow_steps s ON s.step_id = r.step_id"
                " WHERE r.run_id = %s AND r.action = 'request_revision'"
                " ORDER BY r.created_at, r.review_id",
                (run_id,),
            )
        ).fetchall()
    return [
        {"attorney_request": row["comment"]}
        | ({"finding_as_drafted": row["assertion"]} if row["assertion"] else {})
        for row in rows
    ]


class ReviewService:
    def __init__(
        self,
        database: Database,
        security: SecurityRepository,
        approvals: ApprovalService,
        engine: WorkflowEngine | None,
    ) -> None:
        self._db = database
        self._security = security
        self._approvals = approvals
        self._engine = engine
        self._runs = WorkflowStore(database)

    async def _run(
        self, actor: Actor, run_id: uuid.UUID, matter_id: uuid.UUID | None = None
    ) -> RunRecord:
        run = await self._runs.get(actor.tenant_id, run_id)
        if run is None or matter_id not in (None, run.matter_id):
            raise AuthorizationError("run not found")
        await self._security.require_matter(actor, run.matter_id, Permission.VIEW_MATTER)
        return run

    async def targets(self, actor: Actor, run_id: uuid.UUID) -> list[ReviewTarget]:
        await self._run(actor, run_id)
        async with self._db.transaction() as conn:
            report = await _current_report(conn, run_id)
        return review_targets(report["output"]) if report else []

    async def submit(self, actor: Actor, request: ReviewRequest) -> ReviewOutcome:
        comment = request.action is ReviewAction.COMMENT
        permission = Permission.VIEW_MATTER if comment else Permission.APPROVE_OUTPUT
        actor.require(permission)
        await self._security.require_matter(actor, request.matter_id, permission)
        if request.run_id is None:
            return await self._on_item(actor, request)
        run = await self._run(actor, request.run_id, request.matter_id)
        if request.action is ReviewAction.REQUEST_REVISION:
            return await self._revise(actor, request, run)
        if request.action is ReviewAction.REQUEST_RESEARCH:
            return await self._follow_up(actor, request, run)
        if request.target_type is TargetType.REPORT and not comment:
            return await self._decide_gate(actor, request, run.run_id)
        async with self._db.transaction() as conn:
            report, _target = _matching(await _current_report(conn, run.run_id), request)
            review_id = await insert_review(conn, actor, _record(request, report))
        return ReviewOutcome(review_id=review_id, action=request.action)

    async def _decide_gate(
        self, actor: Actor, request: ReviewRequest, run_id: uuid.UUID
    ) -> ReviewOutcome:
        async with self._db.transaction() as conn:
            report, _target = _matching(await _current_report(conn, run_id), request)
        if report["gate_status"] != GateStatus.PENDING:
            raise ApprovalError("the report has no pending approval gate")
        status, review_id = await self._approvals.review_decision(
            actor,
            report["gate_id"],
            approve=request.action is ReviewAction.APPROVE,
            subject_sha256=request.target_sha256,
            rationale=request.comment,
        )
        return ReviewOutcome(review_id=review_id, action=request.action, gate_status=status)

    async def _revise(self, actor: Actor, request: ReviewRequest, run: RunRecord) -> ReviewOutcome:
        index = self._engine.step_index(run, REVISION_STEP) if self._engine else None
        if index is None:
            raise InvalidTransitionError("this workflow has no synthesis step to revise")
        async with self._db.transaction() as conn:
            await conn.execute(
                "SELECT 1 FROM workflow_runs WHERE run_id = %s FOR UPDATE", (run.run_id,)
            )
            earlier = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM reviews"
                    " WHERE run_id = %s AND action = 'request_revision'",
                    (run.run_id,),
                )
            ).fetchone()
            if earlier is not None and earlier["n"] >= MAX_REVISIONS:
                raise InvalidTransitionError(
                    f"this run was already revised {MAX_REVISIONS} times; start a new run"
                )
            report, _target = _matching(await _current_report(conn, run.run_id), request)
            invalidated = await self._approvals.rewind_within(conn, actor, run.run_id, index)
            review_id = await insert_review(conn, actor, _record(request, report))
        return ReviewOutcome(
            review_id=review_id, action=request.action, invalidated_gates=invalidated
        )

    async def _follow_up(
        self, actor: Actor, request: ReviewRequest, run: RunRecord
    ) -> ReviewOutcome:
        question = run.input.get("question")
        if self._engine is None or not isinstance(question, str):
            raise InvalidTransitionError("more research can be requested on research reports")
        async with self._db.transaction() as conn:
            _matching(await _current_report(conn, run.run_id), request)
        # The finding is earlier model output: it stays out of the question, which later
        # steps treat as the attorney's own words. The review links run and finding.
        follow_up = RunRequest(
            matter_id=run.matter_id,
            workflow_type=run.workflow_type,
            payload={
                **run.input,
                "question": f"{question}\n\nAttorney follow-up request: {request.comment}",
            },
            snapshot_id=run.snapshot_id,
        )
        created: list[uuid.UUID] = []

        async def link(conn: Connection, follow_up_run_id: uuid.UUID) -> None:
            # Re-checked in the run's own transaction: the review and its run are one write,
            # and the share lock serializes with a concurrent revision of the same run.
            await conn.execute(
                "SELECT 1 FROM workflow_runs WHERE run_id = %s FOR SHARE", (run.run_id,)
            )
            current, _target = _matching(await _current_report(conn, run.run_id), request)
            record = _record(request, current, follow_up_run_id=follow_up_run_id)
            created.append(await insert_review(conn, actor, record))

        try:
            run_id = await self._engine.start(actor, follow_up, link=link)
        except ValidationError as error:
            raise PolicyViolationError(
                "the follow-up question would exceed the workflow's input limits;"
                " shorten the request"
            ) from error
        return ReviewOutcome(review_id=created[0], action=request.action, follow_up_run_id=run_id)

    async def _on_item(self, actor: Actor, request: ReviewRequest) -> ReviewOutcome:
        if request.action is not ReviewAction.COMMENT:
            raise InvalidTransitionError(
                "ontology relationships and context items are decided through their own"
                " review endpoints; only comments are recorded here"
            )
        if request.target_type is TargetType.CONTEXT_ITEM:
            query = (
                "SELECT content_sha256 AS sha FROM context_items WHERE item_id::text = %s"
                " AND tenant_id = %s AND matter_id = %s"
            )
            args: tuple[Any, ...] = (request.target_id, actor.tenant_id, request.matter_id)
        else:
            query = (
                "SELECT content_sha256 AS sha FROM ontology_edges"
                " WHERE edge_id = %s AND tenant_id = %s"
            )
            args = (request.target_id, actor.tenant_id)
        async with self._db.transaction() as conn:
            row = await (await conn.execute(query, args)).fetchone()
            if row is None:
                raise AuthorizationError("review target not found")
            if row["sha"].strip() != request.target_sha256:
                raise ApprovalError("the item changed since it was shown; review it again")
            record = ReviewRecord(
                matter_id=request.matter_id,
                target_type=request.target_type.value,
                target_id=request.target_id,
                target_sha256=request.target_sha256,
                action=request.action.value,
                comment=request.comment,
            )
            review_id = await insert_review(conn, actor, record)
        return ReviewOutcome(review_id=review_id, action=request.action)

    async def for_run(self, actor: Actor, run_id: uuid.UUID, limit: int) -> list[ReviewView]:
        run = await self._run(actor, run_id)
        return await self._list(
            " WHERE r.tenant_id = %s AND r.run_id = %s", (run.tenant_id, run_id), limit
        )

    async def for_matter(self, actor: Actor, matter_id: uuid.UUID, limit: int) -> list[ReviewView]:
        await self._security.require_matter(actor, matter_id, Permission.VIEW_MATTER)
        return await self._list(
            " WHERE r.tenant_id = %s AND r.matter_id = %s", (actor.tenant_id, matter_id), limit
        )

    async def _list(self, where: str, args: tuple[Any, ...], limit: int) -> list[ReviewView]:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    _LIST + where + " ORDER BY r.created_at DESC, r.review_id LIMIT %s",
                    (*args, limit),
                )
            ).fetchall()
        return [_view(dict(r)) for r in rows]
