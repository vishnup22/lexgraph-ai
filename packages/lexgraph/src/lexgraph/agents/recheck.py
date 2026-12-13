"""Re-verification of supported research assertions against possible contrary authority
(research v3, LEX-007).

Each supported or partially supported assertion is assessed again by the independent
verifier, shown only the passages that the contrary-authority search found. The usual rules
apply (``agents.verify``): a CONTRADICTED result counts only with verified quotations. The
result is a flag for the attorney; it never changes the assertion's own status, which rests
on its own evidence.
"""

from pydantic import BaseModel

from lexgraph.agents.evidence import load_evidence
from lexgraph.agents.issues import ContrarySearch
from lexgraph.agents.research import AgentServices, Verification
from lexgraph.agents.verify import (
    AssertionStatus,
    AssertionVerifier,
    Claim,
    QuoteResult,
)
from lexgraph.common.errors import BudgetExceededError
from lexgraph.verification.lookup import SnapshotDecisionLookup
from lexgraph.workflows.model import StepContext

MAX_RECHECKS = 10
MAX_CONTRARY_EVIDENCE = 8
# The recheck is advisory: it never spends the calls later steps need. It keeps two calls
# for the challenge step (one retry) and counts two per recheck (one invalid-output retry).
RESERVED_CALLS = 2
CALLS_PER_CHECK = 2
_POSITIVE = (AssertionStatus.SUPPORTED, AssertionStatus.PARTIALLY_SUPPORTED)


class ContraryCheck(BaseModel):
    assertion: int  # index into the verified assertions
    status: AssertionStatus  # against the contrary candidates only
    verifier_quotes: list[QuoteResult]
    issues: list[str]


class Recheck(BaseModel):
    checks: list[ContraryCheck]
    not_rechecked: list[int]  # supported assertions not rechecked: reported
    not_rechecked_reason: str | None = None
    evidence_not_shown: list[str]  # contrary candidates beyond MAX_CONTRARY_EVIDENCE
    skipped_reason: str | None = None


async def recheck(services: AgentServices, ctx: StepContext) -> Recheck:
    contrary = ctx.output("contrary", ContrarySearch)
    assertions = ctx.output("verify", Verification).assertions
    positive = [i for i, a in enumerate(assertions) if a.status in _POSITIVE]
    candidates = [f.paragraph_id for f in contrary.findings]
    if not candidates or not positive:
        reason = "no contrary candidates" if not candidates else "no supported assertion"
        return Recheck(checks=[], not_rechecked=[], evidence_not_shown=[], skipped_reason=reason)
    await ctx.checkpoint()
    evidence = await load_evidence(services.corpus, candidates[:MAX_CONTRARY_EVIDENCE])
    verifier = AssertionVerifier(
        services.gateway, SnapshotDecisionLookup(services.database, ctx.snapshot_id)
    )
    budget = ctx.budget
    affordable = (budget.max_calls - budget.calls - budget.in_flight - RESERVED_CALLS) // (
        CALLS_PER_CHECK
    )
    selected = positive[: max(0, min(MAX_RECHECKS, affordable))]
    reason = "the recheck limit" if len(selected) == MAX_RECHECKS else "the remaining model budget"
    checks: list[ContraryCheck] = []
    for index in selected:
        claim = Claim(text=assertions[index].text, kind=assertions[index].kind)
        try:
            result = await verifier.assess(ctx, claim, evidence)
        except BudgetExceededError:  # e.g. the token budget: stop, and say so
            reason = "the remaining model budget"
            break
        checks.append(
            ContraryCheck(
                assertion=index,
                status=result.status,
                verifier_quotes=result.verifier_quotes,
                issues=result.issues,
            )
        )
    not_rechecked = positive[len(checks) :]
    return Recheck(
        checks=checks,
        not_rechecked=not_rechecked,
        not_rechecked_reason=reason if not_rechecked else None,
        evidence_not_shown=candidates[MAX_CONTRARY_EVIDENCE:] + list(evidence.omitted),
    )


def recheck_flags(recheck: Recheck | None) -> list[str]:
    """Quality flags for the attorney: contradictions, and everything not rechecked."""
    if recheck is None:
        return []
    flags = [
        f"Assertion {c.assertion + 1} may be contradicted by possible contrary authority "
        "(verified quotations): review before relying on it."
        for c in recheck.checks
        if c.status is AssertionStatus.CONTRADICTED
    ]
    flags += [
        f"Assertion {c.assertion + 1} could not be rechecked against contrary authority "
        "(no reliable verdict)."
        for c in recheck.checks
        if c.status is AssertionStatus.UNVERIFIED
    ]
    if recheck.not_rechecked:
        numbers = ", ".join(str(i + 1) for i in recheck.not_rechecked)
        flags.append(
            f"Assertions {numbers} were not rechecked against contrary authority "
            f"({recheck.not_rechecked_reason})."
        )
    if recheck.evidence_not_shown:
        flags.append(
            f"{len(recheck.evidence_not_shown)} contrary candidates were not shown to the "
            "recheck (limit)."
        )
    return flags
