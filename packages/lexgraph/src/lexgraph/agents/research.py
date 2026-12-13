"""Research workflow: plan -> retrieve -> synthesize -> verify -> challenge -> report (gate).

Every model step has one responsibility and a typed contract; every deterministic step is
code. The final report is a draft until an attorney approves it at the gate.
"""

import json
import uuid
from collections import Counter
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.contracts import DraftFindings, OpposingAnalysis, ResearchPlan
from lexgraph.agents.evidence import load_evidence
from lexgraph.agents.matter_context import context_note, matter_context
from lexgraph.agents.verify import (
    AssertionStatus,
    AssertionVerifier,
    Claim,
    QuoteResult,
    VerifiedAssertion,
    quote_results,
)
from lexgraph.common.hashing import sha256_text
from lexgraph.context.model import ContextRole
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.retrieval.pipeline import RetrievalPipeline
from lexgraph.retrieval.types import MetadataFilter, RetrievalTrace, SearchCoverage
from lexgraph.verification.lookup import SnapshotDecisionLookup
from lexgraph.verification.support import check_support
from lexgraph.workflows.model import ContextPackage, StepContext, StepSpec, WorkflowDefinition
from lexgraph.workflows.reviews import revision_notes

DISCLAIMER = (
    "DRAFT FOR ATTORNEY REVIEW. Generated with automated assistance; not legal advice and not "
    "relied upon until approved by a supervising attorney."
)


@dataclass(frozen=True, slots=True)
class AgentServices:
    gateway: ModelGateway
    retrieval: RetrievalPipeline
    corpus: CorpusRepository
    database: Database


class ResearchInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str = Field(min_length=10, max_length=4000)
    filters: MetadataFilter = MetadataFilter()
    conversation_id: uuid.UUID | None = None  # a follow-up: earlier questions are context


class Planned(BaseModel):
    """The plan, and what matter context it was made with (LEX-004)."""

    issues: list[str]
    queries: list[str]
    context_version: int | None = None
    context_shown: int = 0
    context_omitted: dict[str, int] = Field(default_factory=dict)


class Retrieved(BaseModel):
    paragraph_ids: list[str]
    trace: RetrievalTrace


class Synthesis(BaseModel):
    findings: DraftFindings
    evidence_ids: list[str]
    omitted_evidence: list[str]


class Verification(BaseModel):
    assertions: list[VerifiedAssertion]


class CheckedCounterargument(BaseModel):
    argument: str
    kind: str
    support: list[QuoteResult]
    supported: bool


class Challenge(BaseModel):
    counterarguments: list[CheckedCounterargument]
    unsupported_concerns: list[str]
    skipped_reason: str | None = None


class ResearchReport(BaseModel):
    question: str
    snapshot_id: int
    corpus_versions: int
    coverage_note: str
    status_counts: dict[str, int]
    assertions: list[VerifiedAssertion]
    unanswered: list[str]
    counterarguments: list[CheckedCounterargument]
    unsupported_concerns: list[str]
    retrieval_failures: dict[str, str]
    omitted_evidence: list[str]
    matter_context: str = "No matter context was used."
    disclaimer: str = DISCLAIMER


class ResearchSteps:
    def __init__(self, services: AgentServices) -> None:
        self._s = services
        self._gateway = services.gateway

    async def plan(self, ctx: StepContext) -> Planned:
        request = ResearchInput.model_validate(ctx.input)
        context = await matter_context(
            ctx,
            self._s.database,
            (ContextRole.RESEARCHER, request.question),
            request.conversation_id,
        )
        prompt = self._gateway.prompts.render(  # pinned: research v1 runs stay reproducible
            "research_planner",
            {"question": request.question, "context": context.render()},
            version=2,
        )
        content = {
            "question": request.question,
            "prompt_hash": prompt.content_hash,
            "rendered_sha256": sha256_text(prompt.system + prompt.user),
            "matter_context": context.summary(),
        }
        ctx.record(ContextPackage(prompt_key=prompt.key, evidence_ids=(), content=content))
        await ctx.checkpoint()
        plan = await ctx.guarded(self._gateway.generate(prompt, ResearchPlan, ctx.budget))
        return Planned(
            issues=plan.issues,
            queries=plan.queries,
            context_version=context.context_version,
            context_shown=len(context.entries),
            context_omitted=dict(Counter(o.reason.value for o in context.omitted)),
        )

    async def retrieve(self, ctx: StepContext) -> Retrieved:
        request = ResearchInput.model_validate(ctx.input)
        queries = [request.question, *ctx.output("plan", Planned).queries]
        await ctx.checkpoint()
        passages, trace = await self._s.retrieval.retrieve(
            queries, ctx.snapshot_id, request.filters, ctx.tenant_id
        )
        return Retrieved(paragraph_ids=[p.paragraph_id for p in passages], trace=trace)

    async def synthesize(self, ctx: StepContext) -> Synthesis:
        question = ResearchInput.model_validate(ctx.input).question
        retrieved = ctx.output("retrieve", Retrieved).paragraph_ids
        await ctx.checkpoint()
        evidence = await load_evidence(self._s.corpus, retrieved)
        omitted = list(evidence.omitted)
        # A revision request (LEX-008) is shown to the next draft; without one the original
        # prompt version is used, so earlier runs stay reproducible.
        revisions = await revision_notes(self._s.database, ctx.run_id)
        if not evidence.passages:
            unanswered = [f"No evidence retrieved: {question}"] + [
                f"Revision request not addressed (no evidence): {r['attorney_request']}"
                for r in revisions
            ]
            empty = DraftFindings(assertions=[], unanswered=unanswered)
            return Synthesis(findings=empty, evidence_ids=[], omitted_evidence=omitted)
        variables = {"question": question, "evidence": evidence.block()}
        if revisions:  # JSON: neither field can break out of its place in the prompt
            variables["revisions"] = json.dumps(revisions, ensure_ascii=False, indent=1)
        prompt = self._gateway.prompts.render(
            "synthesizer", variables, version=2 if revisions else 1
        )
        shown: dict[str, object] = {"question": question}
        if revisions:
            shown["revision_requests"] = revisions
        ctx.record(evidence.package(prompt, shown))
        await ctx.checkpoint()
        findings = await ctx.guarded(self._gateway.generate(prompt, DraftFindings, ctx.budget))
        return Synthesis(
            findings=findings, evidence_ids=sorted(evidence.scope), omitted_evidence=omitted
        )

    async def verify(self, ctx: StepContext) -> Verification:
        synthesis = ctx.output("synthesize", Synthesis)
        await ctx.checkpoint()
        evidence = await load_evidence(self._s.corpus, synthesis.evidence_ids)
        verifier = AssertionVerifier(
            self._gateway, SnapshotDecisionLookup(self._s.database, ctx.snapshot_id)
        )
        results = []
        for item in synthesis.findings.assertions:
            claim = Claim(text=item.text, kind=item.kind.value, support=tuple(item.support))
            results.append(await verifier.verify(ctx, claim, evidence))
        return Verification(assertions=results)

    async def challenge(self, ctx: StepContext) -> Challenge:
        positive = (AssertionStatus.SUPPORTED, AssertionStatus.PARTIALLY_SUPPORTED)
        accepted = [
            a.text for a in ctx.output("verify", Verification).assertions if a.status in positive
        ]
        if not accepted:
            return Challenge(
                counterarguments=[],
                unsupported_concerns=[],
                skipped_reason="no supported assertions to challenge",
            )
        retrieved = ctx.output("retrieve", Retrieved).paragraph_ids
        await ctx.checkpoint()
        evidence = await load_evidence(self._s.corpus, retrieved)
        position = "\n".join(f"- {text}" for text in accepted)
        prompt = self._gateway.prompts.render(
            "opposing_counsel", {"position": position, "evidence": evidence.block()}
        )
        ctx.record(evidence.package(prompt, {"position": position}))
        await ctx.checkpoint()
        analysis = await ctx.guarded(self._gateway.generate(prompt, OpposingAnalysis, ctx.budget))
        checked = []
        for counter in analysis.counterarguments:
            checks = check_support(list(counter.support), evidence.registry, evidence.scope)
            results = quote_results(checks)
            checked.append(
                CheckedCounterargument(
                    argument=counter.argument,
                    kind=counter.kind.value,
                    support=results,
                    # Every quotation must verify: genuine text never offsets a fabrication.
                    supported=bool(results) and all(r.passed for r in results),
                )
            )
        return Challenge(
            counterarguments=checked, unsupported_concerns=analysis.unsupported_concerns
        )

    async def report(self, ctx: StepContext) -> ResearchReport:
        assertions = ctx.output("verify", Verification).assertions
        synthesis = ctx.output("synthesize", Synthesis)
        challenge = ctx.output("challenge", Challenge)
        trace = ctx.output("retrieve", Retrieved).trace
        failures = trace.failures
        examined = len(synthesis.evidence_ids)
        return ResearchReport(
            question=ResearchInput.model_validate(ctx.input).question,
            snapshot_id=ctx.snapshot_id,
            corpus_versions=trace.coverage.snapshot_versions,
            coverage_note=coverage_note(ctx.snapshot_id, trace.coverage, examined),
            status_counts=status_counts(assertions),
            assertions=assertions,
            unanswered=synthesis.findings.unanswered,
            counterarguments=challenge.counterarguments,
            unsupported_concerns=challenge.unsupported_concerns,
            retrieval_failures={method.value: reason for method, reason in failures.items()},
            omitted_evidence=synthesis.omitted_evidence,
            matter_context=_context_note(ctx.output("plan", Planned)),
        )


def merge_coverage(total: SearchCoverage | None, one: SearchCoverage) -> SearchCoverage:
    """Combine one search's coverage with a running total (same snapshot and filter each time).
    Per-search counts are summed, and a limited graph scan in any search is kept; the
    returned counts are replaced by distinct totals by the caller."""
    if total is None:
        return one.model_copy()
    total.candidates += one.candidates
    total.filtered_hits_dropped += one.filtered_hits_dropped
    total.duplicates_merged += one.duplicates_merged
    total.hops_run = max(total.hops_run, one.hops_run)
    total.graph_scan_limited |= one.graph_scan_limited
    return total


def _context_note(plan: Planned) -> str:
    return context_note(plan.context_version, plan.context_shown, plan.context_omitted)


def status_counts(assertions: list[VerifiedAssertion]) -> dict[str, int]:
    return {s.value: sum(a.status is s for a in assertions) for s in AssertionStatus}


def coverage_note(snapshot_id: int, coverage: SearchCoverage | None, examined: int) -> str:
    """What was searched, returned and examined, kept distinct: the eligible corpus was
    searched through indexes, not read; only the passages supplied to the analysis were
    examined. Counts only PUBLIC versions (the only ones retrieval may return)."""
    absence = "Absence of an authority here is not evidence that none exists."
    if coverage is None:
        return f"No corpus search was run against snapshot {snapshot_id}. {absence}"
    eligible = f"{coverage.eligible_versions} of {coverage.snapshot_versions}"
    limited = (
        "Graph expansion stopped at its page limit; related passages may not have been considered. "
        if coverage.graph_scan_limited
        else ""
    )
    return (
        f"Eligible corpus: {eligible} shared document versions in snapshot {snapshot_id}"
        f"{'' if coverage.eligible_versions == coverage.snapshot_versions else ' (after filters)'}"
        ", searched through indexes, not read in full. "
        f"Retrieval returned {coverage.returned_passages} passages from "
        f"{coverage.returned_documents} documents; {examined} passages were examined in the "
        f"analysis. {limited}{absence}"
    )


def research_workflow(services: AgentServices) -> WorkflowDefinition:
    steps = ResearchSteps(services)
    return WorkflowDefinition(
        "research",
        1,
        ResearchInput,
        [
            StepSpec("plan", steps.plan),
            StepSpec("retrieve", steps.retrieve),
            StepSpec("synthesize", steps.synthesize),
            StepSpec("verify", steps.verify),
            StepSpec("challenge", steps.challenge),
            StepSpec("report", steps.report, gate="attorney_review"),
        ],
    )
