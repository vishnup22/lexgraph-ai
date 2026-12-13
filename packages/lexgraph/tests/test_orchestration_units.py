"""Deterministic parts of research v2 (LEX-006): issue planning, sufficiency, evidence
consolidation, the quality review, bounded parallelism, guarded calls, trace merging."""

import asyncio
import uuid

import pytest

from lexgraph.agents.contracts import FollowUpQueries, IssuePlan
from lexgraph.agents.issues import (
    MAX_EVIDENCE_PARAGRAPHS,
    MAX_ISSUES,
    MAX_PARALLEL,
    ContraryFinding,
    ContrarySearch,
    IssueResearch,
    IssueState,
    add_found,
    assess,
    consolidate,
    plan_issues,
    quality_review,
)
from lexgraph.agents.orchestration import _bounded, _merge_traces
from lexgraph.agents.recheck import ContraryCheck, Recheck, recheck_flags
from lexgraph.agents.verify import AssertionStatus, QuoteResult, VerifiedAssertion
from lexgraph.common.errors import AuthorizationError, BudgetExceededError, RunCancelledError
from lexgraph.gateway.client import ChatRequest, ChatResult
from lexgraph.gateway.config import GatewayConfig, ModelRole, ModelRoute
from lexgraph.gateway.gateway import Budget, ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.retrieval.types import RetrievalMethod, RetrievalTrace, SearchCoverage
from lexgraph.workflows.model import StepContext, StepSpec, WorkflowDefinition

pytestmark = pytest.mark.anyio
P = "synthetic:doc{d}@{v}#p{n}"


def _paragraph(document: int, n: int) -> str:
    return P.format(d=document, v="0123456789abcdef", n=n)


def _assertion(status: AssertionStatus, paragraph: str, passed: bool = True) -> VerifiedAssertion:
    quote = QuoteResult(evidence_id=paragraph, quote="q", passed=passed, match="exact", reason=None)
    return VerifiedAssertion(
        text="t",
        kind="rule",
        status=status,
        support=[quote],
        verifier_verdict=None,
        verifier_quotes=[],
        verifier_rationale=None,
        citations=[],
        issues=[],
    )


def test_plans_are_capped_deduplicated_and_never_silently_dropped() -> None:
    plan = IssuePlan.model_validate(
        {
            "issues": [
                {"issue": "Issue A", "queries": ["shared query", "Shared  QUERY", "a2", "a3"]},
                {"issue": "issue a", "queries": ["x"]},
                *[{"issue": f"Issue {n}", "queries": ["shared query"]} for n in range(6)],
            ]
        }
    )
    research = plan_issues(plan)
    assert len(research.issues) == MAX_ISSUES
    assert research.issues[0].queries == ["Issue A", "shared query", "a2", "a3"]
    assert research.issues[1].queries == ["Issue 0"]  # its query was already used
    assert research.not_researched == [
        "issue a (repeats an earlier issue or query)",
        "Issue 4",
        "Issue 5",
    ]


def test_sufficiency_needs_passages_from_several_documents() -> None:
    issue = IssueState(index=0, issue="i", queries=["i"])
    add_found(issue, [(_paragraph(1, n), "doc1") for n in range(1, 5)], [])
    assess(issue)
    assert not issue.sufficient  # four passages, one document
    add_found(issue, [(_paragraph(2, 1), "doc2"), (_paragraph(1, 1), "doc1")], ["dense"])
    add_found(issue, [], ["dense"])
    assess(issue)
    assert issue.sufficient
    assert issue.failures == ["dense"]
    assert issue.reason == "5 passages from 2 documents"


def test_consolidation_is_round_robin_and_reports_what_it_leaves_out() -> None:
    first = IssueState(
        index=0, issue="a", queries=["a"], paragraph_ids=[_paragraph(1, n) for n in range(1, 31)]
    )
    second = IssueState(
        index=1, issue="b", queries=["b"], paragraph_ids=[_paragraph(2, n) for n in range(1, 31)]
    )
    research = IssueResearch(issues=[first, second], not_researched=[], passes=1)
    contrary = ContrarySearch(
        queries={0: ["c"]},
        findings=[
            ContraryFinding(issue=0, paragraph_id=_paragraph(3, 1), document_id="doc3", title="t")
        ],
        failures=[],
    )
    kept, beyond = consolidate(research, contrary)
    assert len(kept) == MAX_EVIDENCE_PARAGRAPHS
    assert kept[:3] == [_paragraph(1, 1), _paragraph(2, 1), _paragraph(3, 1)]
    assert len(beyond) == 61 - MAX_EVIDENCE_PARAGRAPHS
    assert not set(kept) & set(beyond)


def test_the_quality_review_flags_only_from_exact_rules() -> None:
    covered = IssueState(
        index=0, issue="a", queries=["a"], paragraph_ids=[_paragraph(1, 1)], sufficient=True
    )
    bare = IssueState(
        index=1, issue="b", queries=["b"], paragraph_ids=[_paragraph(2, 1)], reason="thin"
    )
    research = IssueResearch(issues=[covered, bare], not_researched=["c"], passes=2)
    contrary = ContrarySearch(
        queries={},
        findings=[
            ContraryFinding(issue=0, paragraph_id=_paragraph(3, 1), document_id="d", title="t")
        ],
        failures=["search failed: RuntimeError"],
    )
    assertions = [
        _assertion(AssertionStatus.SUPPORTED, _paragraph(1, 1) + ":0-5"),
        _assertion(AssertionStatus.SUPPORTED, _paragraph(2, 1), passed=False),  # quote failed
        _assertion(AssertionStatus.INTEGRITY_FAILURE, _paragraph(2, 1)),
    ]
    review = quality_review(research, contrary, assertions, 0, ["A recheck flag."])
    assert [f.supported for f in review.findings] == [1, 0]
    assert review.flags == [
        "Issue 2 has no supported finding.",
        "Issue 2 remains insufficiently researched: thin.",
        "1 planned issues were not researched (limit).",
        "1 assertions failed integrity checks (fabricated or altered support).",
        "Possible contrary authority was retrieved but no counterargument was supported: "
        "review the contrary candidates.",
        "The contrary-authority search was degraded.",
        "A recheck flag.",
    ]
    clean = quality_review(
        research.model_copy(update={"not_researched": []}),
        ContrarySearch(queries={}, findings=[], failures=[]),
        assertions[:1],
        1,
        [],
    )
    assert clean.flags == [
        "Issue 2 has no supported finding.",
        "Issue 2 remains insufficiently researched: thin.",
    ]


async def test_parallel_branches_are_bounded_and_fatal_errors_propagate_unwrapped() -> None:
    running, peak = 0, 0

    async def branch(n: int) -> int:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return n

    assert await _bounded([lambda n=n: branch(n) for n in range(8)]) == list(range(8))
    assert peak == MAX_PARALLEL

    async def fail(error: Exception) -> int:
        raise error

    with pytest.raises(BudgetExceededError):
        await _bounded([lambda: fail(ValueError("x")), lambda: fail(BudgetExceededError("b"))])
    with pytest.raises(ValueError, match="plain"):
        await _bounded([lambda: fail(ValueError("plain"))])


def _ctx(authorize: object) -> StepContext:
    return StepContext(
        run_id=uuid.uuid4(),
        tenant_id="t",
        matter_id=uuid.uuid4(),
        snapshot_id=1,
        input={},
        outputs={},
        budget=Budget(max_calls=1, max_input_tokens=1, max_output_tokens=1),
        authorize=authorize,  # type: ignore[arg-type]
    )


async def test_guarded_calls_return_or_are_cancelled_on_revocation_or_cancellation() -> None:
    async def allowed() -> None:
        return None

    async def value() -> str:
        await asyncio.sleep(0.03)
        return "done"

    assert await _ctx(allowed).guarded(value(), poll_seconds=0.01) == "done"
    for error in (RunCancelledError("c"), AuthorizationError("r")):
        abandoned = asyncio.Event()

        async def hang(abandoned: asyncio.Event = abandoned) -> str:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                abandoned.set()
                raise
            return "never"

        async def refuse(error: Exception = error) -> None:
            raise error

        with pytest.raises(type(error)):
            await _ctx(refuse).guarded(hang(), poll_seconds=0.01)
        assert abandoned.is_set()


def test_traces_merge_methods_counts_failures_and_coverage() -> None:
    one = RetrievalTrace(
        query="a",
        methods_requested=[RetrievalMethod.LEXICAL],
        hits_per_method={RetrievalMethod.LEXICAL: 2},
        stale_hits_dropped=1,
        coverage=SearchCoverage(candidates=3),
    )
    two = RetrievalTrace(
        query="b",
        methods_requested=[RetrievalMethod.LEXICAL, RetrievalMethod.CITATION],
        hits_per_method={RetrievalMethod.LEXICAL: 1},
        failures={RetrievalMethod.CITATION: "unavailable"},
        coverage=SearchCoverage(candidates=4),
    )
    assert _merge_traces(None, None) is None
    merged = _merge_traces(_merge_traces(None, one), two)
    assert merged is not None
    assert merged.methods_requested == [RetrievalMethod.LEXICAL, RetrievalMethod.CITATION]
    assert merged.hits_per_method == {RetrievalMethod.LEXICAL: 3}
    assert merged.failures == {RetrievalMethod.CITATION: "unavailable"}
    assert merged.stale_hits_dropped == 1
    assert merged.coverage.candidates == 7
    assert one.hits_per_method == {RetrievalMethod.LEXICAL: 2}  # the input is not mutated
    assert _merge_traces(merged, None) is merged


def test_definitions_resolve_earlier_versions() -> None:
    async def step(_ctx: StepContext) -> IssueResearch:
        raise NotImplementedError

    old = WorkflowDefinition("w", 1, IssuePlan, [StepSpec("a", step)])
    new = WorkflowDefinition("w", 2, IssuePlan, [StepSpec("a", step)], previous=(old,))
    assert new.for_version(2) is new
    assert new.for_version(1) is old
    assert new.for_version(3) is None


class SlowBackend:
    """MOCK chat backend: answers after a pause, so calls overlap."""

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        await asyncio.sleep(0.02)
        return ChatResult(
            text='{"queries": []}',
            model_id=route.model_id,
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
            finish_reason="stop",
            attempts=1,
        )


async def test_concurrent_calls_cannot_overrun_the_call_budget() -> None:
    """Review regression: every concurrent call passed the check before any was charged."""
    route = ModelRoute(base_url="https://models.invalid/v1", model_id="mock")
    routes = dict.fromkeys(ModelRole, route)
    routes[ModelRole.EVIDENCE_VERIFIER] = route.model_copy(update={"model_id": "mock-b"})
    gateway = ModelGateway(
        GatewayConfig(routes=routes),
        PromptRegistry.builtin(),
        SlowBackend(),
    )
    prompt = gateway.prompts.render("follow_up_planner", {"issue": "i", "tried": "-", "found": "-"})
    budget = Budget(max_calls=2, max_input_tokens=100, max_output_tokens=100)
    results = await asyncio.gather(
        *(gateway.generate(prompt, FollowUpQueries, budget) for _ in range(5)),
        return_exceptions=True,
    )
    assert sum(isinstance(r, FollowUpQueries) for r in results) == 2
    assert sum(isinstance(r, BudgetExceededError) for r in results) == 3
    assert budget.calls == 2
    assert budget.in_flight == 0


def test_recheck_flags_report_contradictions_and_everything_not_rechecked() -> None:
    def check(index: int, status: AssertionStatus) -> ContraryCheck:
        return ContraryCheck(assertion=index, status=status, verifier_quotes=[], issues=[])

    recheck = Recheck(
        checks=[
            check(0, AssertionStatus.CONTRADICTED),
            check(1, AssertionStatus.UNVERIFIED),
            check(2, AssertionStatus.UNSUPPORTED),
        ],
        not_rechecked=[4, 6],
        not_rechecked_reason="the remaining model budget",
        evidence_not_shown=["p1", "p2"],
    )
    assert recheck_flags(recheck) == [
        "Assertion 1 may be contradicted by possible contrary authority (verified quotations):"
        " review before relying on it.",
        "Assertion 2 could not be rechecked against contrary authority (no reliable verdict).",
        "Assertions 5, 7 were not rechecked against contrary authority (the remaining model"
        " budget).",
        "2 contrary candidates were not shown to the recheck (limit).",
    ]
    assert recheck_flags(None) == []
    skipped = Recheck(checks=[], not_rechecked=[], evidence_not_shown=[], skipped_reason="x")
    assert recheck_flags(skipped) == []
