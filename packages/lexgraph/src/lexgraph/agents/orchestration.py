"""Research v2: issue-based, multi-pass research with contrary-authority search (LEX-006).

plan -> research (per issue, in parallel) -> contrary -> follow_up_1 -> follow_up_2 ->
retrieve (consolidate) -> synthesize -> verify -> challenge -> quality -> report (gate).

The step list is fixed, so the number of passes is fixed. Model output only proposes issues
and queries; how many are used, whether a pass runs and whether evidence suffices are
decided by deterministic code (``agents.issues``). Every pass is a persisted step, so a run
resumes after the last completed pass. Model calls are guarded: cancelling the run or
revoking access abandons an in-flight call.
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from functools import partial

from pydantic import BaseModel, Field

from lexgraph.agents.contracts import ContraryQueries, FollowUpQueries, IssuePlan
from lexgraph.agents.issues import (
    FOLLOW_UP_PASSES,
    MAX_PARALLEL,
    MAX_QUERIES_PER_ISSUE,
    ContraryFinding,
    ContrarySearch,
    IssueResearch,
    IssueState,
    QualityReview,
    add_found,
    assess,
    consolidate,
    normalized,
    plan_issues,
    quality_review,
)
from lexgraph.agents.matter_context import matter_context
from lexgraph.agents.recheck import Recheck, recheck, recheck_flags
from lexgraph.agents.research import (
    AgentServices,
    Challenge,
    ResearchInput,
    ResearchReport,
    ResearchSteps,
    Retrieved,
    Verification,
    merge_coverage,
    research_workflow,
)
from lexgraph.common.errors import (
    AuthorizationError,
    BudgetExceededError,
    LexGraphError,
    RunCancelledError,
)
from lexgraph.common.hashing import sha256_text
from lexgraph.context.model import ContextRole
from lexgraph.gateway.prompts import RenderedPrompt
from lexgraph.retrieval.types import Passage, RetrievalTrace
from lexgraph.workflows.model import ContextPackage, StepContext, StepSpec, WorkflowDefinition

MAX_CONTRARY_PER_ISSUE = 2
_FATAL = (AuthorizationError, RunCancelledError, BudgetExceededError)


class PlanOutput(BaseModel):
    """Compatible with research v1's ``Planned`` (issues, queries, context fields)."""

    issues: list[str]
    queries: list[str]
    context_version: int | None = None
    context_shown: int = 0
    context_omitted: dict[str, int] = Field(default_factory=dict)
    research: IssueResearch


class Consolidated(Retrieved):
    beyond_limit: list[str]  # found, but past the evidence limit: reported, not used


class ResearchReportV2(ResearchReport):
    issues: list[IssueState]
    not_researched: list[str]
    passes: int
    contrary_candidates: list[ContraryFinding]
    quality_flags: list[str]
    evidence_beyond_limit: list[str]
    contrary_recheck: Recheck | None = None  # research v3 (LEX-007)


async def _bounded[T](calls: Sequence[Callable[[], Awaitable[T]]]) -> list[T]:
    """Run calls with at most MAX_PARALLEL at a time; results in call order. If one raises
    (revocation, cancellation, budget), the others are cancelled and that error propagates
    unwrapped, so the engine handles it as it would from a single call."""
    gate = asyncio.Semaphore(MAX_PARALLEL)

    async def one(call: Callable[[], Awaitable[T]]) -> T:
        async with gate:
            return await call()

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(c)) for c in calls]
    except ExceptionGroup as errors:
        fatal = [e for e in errors.exceptions if isinstance(e, _FATAL)]
        raise (fatal or errors.exceptions)[0] from errors
    return [t.result() for t in tasks]


class OrchestratedSteps:
    def __init__(self, services: AgentServices) -> None:
        self._s = services
        self._gateway = services.gateway
        self.v1 = ResearchSteps(services)  # synthesize, verify, challenge: unchanged

    async def plan(self, ctx: StepContext) -> PlanOutput:
        request = ResearchInput.model_validate(ctx.input)
        context = await matter_context(
            ctx,
            self._s.database,
            (ContextRole.RESEARCHER, request.question),
            request.conversation_id,
        )
        prompt = self._gateway.prompts.render(
            "research_planner",
            {"question": request.question, "context": context.render()},
            version=3,
        )
        content = {
            "question": request.question,
            "prompt_hash": prompt.content_hash,
            "rendered_sha256": sha256_text(prompt.system + prompt.user),
            "matter_context": context.summary(),
        }
        ctx.record(ContextPackage(prompt_key=prompt.key, evidence_ids=(), content=content))
        await ctx.checkpoint()
        plan = await ctx.guarded(self._gateway.generate(prompt, IssuePlan, ctx.budget))
        research = plan_issues(plan)
        return PlanOutput(
            issues=[s.issue for s in research.issues],
            queries=[q for s in research.issues for q in s.queries],
            context_version=context.context_version,
            context_shown=len(context.entries),
            context_omitted=dict(Counter(o.reason.value for o in context.omitted)),
            research=research,
        )

    async def _search(
        self, ctx: StepContext, queries: list[str]
    ) -> tuple[list[Passage], RetrievalTrace, list[str]]:
        """One branch's retrieval. A degraded method (an index down) is recorded on the
        issue and in the trace, and the branch continues with the others. An exception
        (e.g. PostgreSQL unreachable) fails the step, so the engine's bounded retry
        resumes it; it is never turned into an empty result (LEX-006 review)."""
        request = ResearchInput.model_validate(ctx.input)
        await ctx.checkpoint()
        passages, trace = await self._s.retrieval.retrieve(
            queries, ctx.snapshot_id, request.filters, ctx.tenant_id
        )
        return passages, trace, [m.value for m in trace.failures]

    async def _propose[M: BaseModel](
        self, ctx: StepContext, prompt: RenderedPrompt, output: type[M], subject: dict[str, str]
    ) -> tuple[M | None, str | None]:
        """A call proposing queries (contrary or follow-up). Its context package is
        recorded. A failed proposal is returned as a reason, degrading only its branch;
        revocation, cancellation and budget exhaustion stop the run."""
        content = {
            **subject,
            "prompt_hash": prompt.content_hash,
            "rendered_sha256": sha256_text(prompt.system + prompt.user),
        }
        ctx.record(ContextPackage(prompt_key=prompt.key, evidence_ids=(), content=content))
        await ctx.checkpoint()
        try:
            return await ctx.guarded(self._gateway.generate(prompt, output, ctx.budget)), None
        except _FATAL:
            raise
        except LexGraphError as error:
            return None, f"{prompt.key} failed: {type(error).__name__}"

    async def research(self, ctx: StepContext) -> IssueResearch:
        state = ctx.output("plan", PlanOutput).research.model_copy(deep=True)
        results = await _bounded([partial(self._search, ctx, s.queries) for s in state.issues])
        for issue, (passages, trace, failures) in zip(state.issues, results, strict=True):
            add_found(issue, [(p.paragraph_id, p.document_id) for p in passages], failures)
            assess(issue)
            state.trace = _merge_traces(state.trace, trace)
        state.passes = 1
        return state

    async def contrary(self, ctx: StepContext) -> ContrarySearch:
        request = ResearchInput.model_validate(ctx.input)
        research = ctx.output("research", IssueResearch)
        numbered = "\n".join(f"{s.index}. {s.issue}" for s in research.issues)
        prompt = self._gateway.prompts.render(
            "contrary_researcher", {"question": request.question, "issues": numbered}
        )
        proposed, failed = await self._propose(
            ctx, prompt, ContraryQueries, {"question": request.question, "issues": numbered}
        )
        queries: dict[int, list[str]] = {}
        failures = [failed] if failed else []
        for item in proposed.queries if proposed else []:
            if item.issue >= len(research.issues):
                failures.append(f"query for unknown issue {item.issue} ignored")
            elif len(queries.setdefault(item.issue, [])) < MAX_CONTRARY_PER_ISSUE:
                queries[item.issue].append(item.query)
        plan = sorted(queries.items())
        results = await _bounded([partial(self._search, ctx, q) for _issue, q in plan])
        known = {p for s in research.issues for p in s.paragraph_ids}
        findings: list[ContraryFinding] = []
        merged: RetrievalTrace | None = None
        for (issue, _q), (passages, trace, degraded) in zip(plan, results, strict=True):
            failures += degraded
            merged = _merge_traces(merged, trace)
            for p in passages:
                if p.paragraph_id not in known:
                    known.add(p.paragraph_id)
                    findings.append(
                        ContraryFinding(
                            issue=issue,
                            paragraph_id=p.paragraph_id,
                            document_id=p.document_id,
                            title=p.title,
                        )
                    )
        return ContrarySearch(queries=queries, findings=findings, failures=failures, trace=merged)

    def follow_up(self, previous: str) -> Callable[[StepContext], Awaitable[IssueResearch]]:
        async def step(ctx: StepContext) -> IssueResearch:
            return await self._follow_up(ctx, ctx.output(previous, IssueResearch))

        return step

    async def _follow_up(self, ctx: StepContext, before: IssueResearch) -> IssueResearch:
        state = before.model_copy(deep=True, update={"skipped_reason": None})
        targets = [s for s in state.issues if not s.sufficient and not s.exhausted]
        if not targets:
            state.skipped_reason = "every issue is sufficiently researched or exhausted"
            return state
        tried = {normalized(q) for s in state.issues for q in s.queries}  # shared by the pass
        traces = await _bounded([partial(self._refine, ctx, s, tried) for s in targets])
        for trace in traces:
            state.trace = _merge_traces(state.trace, trace)
        state.passes += 1
        return state

    async def _refine(
        self, ctx: StepContext, issue: IssueState, tried: set[str]
    ) -> RetrievalTrace | None:
        """One follow-up for one issue (mutates it); returns the search's trace. A query
        already searched for any issue is not searched again: it would credit one issue's
        evidence to another. ``tried`` is claimed without an await in between, so parallel
        follow-ups never search the same new query twice."""
        prompt = self._gateway.prompts.render(
            "follow_up_planner",
            {
                "issue": issue.issue,
                "tried": "\n".join(f"- {q}" for q in issue.queries),
                "found": "\n".join(f"- {d}" for d in issue.documents) or "(nothing)",
            },
        )
        proposed, failed = await self._propose(
            ctx, prompt, FollowUpQueries, {"issue": issue.issue, "tried": "\n".join(issue.queries)}
        )
        if proposed is None:
            issue.exhausted = True  # no further follow-up for it; reported as degraded
            issue.failures.append(failed or "follow-up failed")
            assess(issue)
            return None
        fresh = {normalized(q): q for q in proposed.queries if normalized(q) not in tried}
        new = list(fresh.values())[: MAX_QUERIES_PER_ISSUE - 1]  # one search's cap
        tried.update(normalized(q) for q in new)
        if not new:
            issue.exhausted = True
            issue.reason += "; no new query to try"
            return None
        issue.queries.extend(new)
        passages, trace, failures = await self._search(ctx, [issue.issue, *new])
        add_found(issue, [(p.paragraph_id, p.document_id) for p in passages], failures)
        assess(issue)
        return trace

    async def retrieve(self, ctx: StepContext) -> Consolidated:
        research = ctx.output(f"follow_up_{FOLLOW_UP_PASSES}", IssueResearch)
        contrary = ctx.output("contrary", ContrarySearch)
        kept, beyond = consolidate(research, contrary)
        question = ResearchInput.model_validate(ctx.input).question
        # The trace covers every search whose results can reach synthesis.
        trace = _merge_traces(_merge_traces(None, research.trace), contrary.trace)
        trace = trace or RetrievalTrace(query=question, methods_requested=[])
        trace = trace.model_copy(update={"query": question})
        # Distinct totals over every search (summed per-search counts would overstate, the
        # first search's would understate): merge_coverage leaves these to the caller.
        found = {p for s in research.issues for p in s.paragraph_ids}
        found |= {f.paragraph_id for f in contrary.findings}
        documents = {d for s in research.issues for d in s.documents}
        documents |= {f.document_id for f in contrary.findings}
        trace.coverage.returned_passages = len(found)
        trace.coverage.returned_documents = len(documents)
        return Consolidated(paragraph_ids=kept, trace=trace, beyond_limit=beyond)

    async def recheck(self, ctx: StepContext) -> Recheck:
        return await recheck(self._s, ctx)

    async def quality(self, ctx: StepContext) -> QualityReview:
        challenge = ctx.output("challenge", Challenge)
        return quality_review(
            ctx.output(f"follow_up_{FOLLOW_UP_PASSES}", IssueResearch),
            ctx.output("contrary", ContrarySearch),
            ctx.output("verify", Verification).assertions,
            sum(1 for c in challenge.counterarguments if c.supported),
            recheck_flags(_recheck(ctx)),
        )

    async def report(self, ctx: StepContext) -> ResearchReportV2:
        base = await self.v1.report(ctx)
        research = ctx.output(f"follow_up_{FOLLOW_UP_PASSES}", IssueResearch)
        return ResearchReportV2(
            **base.model_dump(),
            issues=research.issues,
            not_researched=research.not_researched,
            passes=research.passes,
            contrary_candidates=ctx.output("contrary", ContrarySearch).findings,
            quality_flags=ctx.output("quality", QualityReview).flags,
            evidence_beyond_limit=ctx.output("retrieve", Consolidated).beyond_limit,
            contrary_recheck=_recheck(ctx),
        )


def _recheck(ctx: StepContext) -> Recheck | None:
    """The recheck step's output; research v2 runs have none."""
    return ctx.output("recheck", Recheck) if "recheck" in ctx.outputs else None


def _merge_traces(
    total: RetrievalTrace | None, one: RetrievalTrace | None
) -> RetrievalTrace | None:
    if one is None:
        return total
    if total is None:
        return one.model_copy(deep=True)
    for method in one.methods_requested:
        if method not in total.methods_requested:
            total.methods_requested.append(method)
    for method, hits in one.hits_per_method.items():
        total.hits_per_method[method] = total.hits_per_method.get(method, 0) + hits
    for method, reason in one.failures.items():
        total.failures.setdefault(method, reason)
    total.stale_hits_dropped += one.stale_hits_dropped
    total.coverage = merge_coverage(total.coverage, one.coverage)
    return total


def orchestrated_research_workflow(services: AgentServices) -> WorkflowDefinition:
    """Research v3; v2 and v1 runs still resume with their own steps."""
    steps = OrchestratedSteps(services)
    follow_ups = [
        StepSpec(f"follow_up_{n}", steps.follow_up("research" if n == 1 else f"follow_up_{n - 1}"))
        for n in range(1, FOLLOW_UP_PASSES + 1)
    ]
    head = [
        StepSpec("plan", steps.plan),
        StepSpec("research", steps.research),
        StepSpec("contrary", steps.contrary),
        *follow_ups,
        StepSpec("retrieve", steps.retrieve),
        StepSpec("synthesize", steps.v1.synthesize),
        StepSpec("verify", steps.v1.verify),
    ]
    tail = [
        StepSpec("challenge", steps.v1.challenge),
        StepSpec("quality", steps.quality),
        StepSpec("report", steps.report, gate="attorney_review"),
    ]
    v2 = WorkflowDefinition("research", 2, ResearchInput, [*head, *tail])
    return WorkflowDefinition(
        "research",
        3,
        ResearchInput,
        [*head, StepSpec("recheck", steps.recheck), *tail],
        previous=(v2, research_workflow(services)),
    )
