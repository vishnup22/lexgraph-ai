"""Single-assertion verification (LEX-007): retrieve -> independent verifier -> deterministic
status -> attorney gate.

The assertion is the attorney's (or a third party's) sentence and carries no quotations, so
the verifier must quote the retrieved evidence, and its quotations must verify, before its
verdict counts (``agents.verify`` rules). The explanation is built from the result by fixed
rules; no model writes it.
"""

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.evidence import load_evidence
from lexgraph.agents.research import (
    DISCLAIMER,
    AgentServices,
    Retrieved,
    coverage_note,
)
from lexgraph.agents.verify import (
    AssertionStatus,
    AssertionVerifier,
    Claim,
    VerifiedAssertion,
)
from lexgraph.retrieval.types import MetadataFilter
from lexgraph.verification.lookup import SnapshotDecisionLookup
from lexgraph.workflows.model import StepContext, StepSpec, WorkflowDefinition

MEANING = {
    AssertionStatus.SUPPORTED: (
        "The independent verifier judged the retrieved evidence to support the assertion, "
        "and every quotation it relied on was found verbatim in that evidence."
    ),
    AssertionStatus.PARTIALLY_SUPPORTED: (
        "The verified evidence supports part of the assertion only; read the quotations "
        "and the verifier's rationale for what is not covered."
    ),
    AssertionStatus.UNSUPPORTED: (
        "No support was found in the retrieved evidence. This is not a finding that the "
        "assertion is false: the corpus may not contain the relevant authority."
    ),
    AssertionStatus.CONTRADICTED: (
        "Verified quotations from the retrieved evidence contradict the assertion."
    ),
    AssertionStatus.UNVERIFIED: (
        "No reliable verdict could be reached; the issues below say why. An attorney must "
        "review the evidence."
    ),
    AssertionStatus.INTEGRITY_FAILURE: (
        "Cited support failed integrity checks and was not relied on."
    ),
}


class AssertionInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    assertion: str = Field(min_length=10, max_length=2000)
    filters: MetadataFilter = MetadataFilter()


class Checked(BaseModel):
    result: VerifiedAssertion
    examined: list[str]  # paragraph ids shown to the verifier
    omitted_evidence: list[str]


class AssertionReport(BaseModel):
    assertion: str
    snapshot_id: int
    status: AssertionStatus
    explanation: list[str]
    result: VerifiedAssertion
    coverage_note: str
    retrieval_failures: dict[str, str]
    examined: list[str]
    omitted_evidence: list[str]
    disclaimer: str = DISCLAIMER


def explain(result: VerifiedAssertion) -> list[str]:
    """A plain account of the result, from its recorded parts only."""
    lines = [MEANING[result.status]]
    verified = [q for q in result.verifier_quotes if q.passed]
    if verified:
        lines.append(f"{len(verified)} verifier quotation(s) were found verbatim in the evidence.")
    failed = len(result.verifier_quotes) - len(verified)
    if failed:
        lines.append(f"{failed} verifier quotation(s) could not be found and were not relied on.")
    lines += [f"Citation {c.raw}: {c.status.value.replace('_', ' ')}." for c in result.citations]
    lines += [f"Issue: {issue}." for issue in result.issues]
    return lines


class AssertionSteps:
    def __init__(self, services: AgentServices) -> None:
        self._s = services

    async def retrieve(self, ctx: StepContext) -> Retrieved:
        request = AssertionInput.model_validate(ctx.input)
        await ctx.checkpoint()
        passages, trace = await self._s.retrieval.retrieve(
            [request.assertion], ctx.snapshot_id, request.filters, ctx.tenant_id
        )
        return Retrieved(paragraph_ids=[p.paragraph_id for p in passages], trace=trace)

    async def verify(self, ctx: StepContext) -> Checked:
        request = AssertionInput.model_validate(ctx.input)
        await ctx.checkpoint()
        evidence = await load_evidence(
            self._s.corpus, ctx.output("retrieve", Retrieved).paragraph_ids
        )
        verifier = AssertionVerifier(
            self._s.gateway, SnapshotDecisionLookup(self._s.database, ctx.snapshot_id)
        )
        claim = Claim(text=request.assertion, kind="assertion")
        result = await verifier.assess(ctx, claim, evidence)
        return Checked(
            result=result,
            examined=sorted(evidence.scope),
            omitted_evidence=list(evidence.omitted),
        )

    async def report(self, ctx: StepContext) -> AssertionReport:
        checked = ctx.output("verify", Checked)
        trace = ctx.output("retrieve", Retrieved).trace
        return AssertionReport(
            assertion=AssertionInput.model_validate(ctx.input).assertion,
            snapshot_id=ctx.snapshot_id,
            status=checked.result.status,
            explanation=explain(checked.result),
            result=checked.result,
            coverage_note=coverage_note(ctx.snapshot_id, trace.coverage, len(checked.examined)),
            retrieval_failures={m.value: r for m, r in trace.failures.items()},
            examined=checked.examined,
            omitted_evidence=checked.omitted_evidence,
        )


def assertion_workflow(services: AgentServices) -> WorkflowDefinition:
    steps = AssertionSteps(services)
    return WorkflowDefinition(
        "assertion_verification",
        1,
        AssertionInput,
        [
            StepSpec("retrieve", steps.retrieve),
            StepSpec("verify", steps.verify),
            StepSpec("report", steps.report, gate="attorney_review"),
        ],
    )
