"""Assertion verification: deterministic checks first, then an independent model verifier,
combined by fixed rules. Agreement between models is never treated as proof (principle 11):
a model verdict counts only if the verifier's own quotations verify deterministically.

Final status rules (applied in order):
1. No cited quotation verifies against in-scope evidence -> UNSUPPORTED.
2. Verifier failed (invalid output, call error)           -> UNVERIFIED.
3. Verifier says supported/partially, but none of its quotations verify -> UNVERIFIED.
4. Otherwise the verifier's verdict maps to the status.
Citation problems never raise a status; they are listed as issues that need review.
"""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from lexgraph.agents.contracts import Verdict, VerifierJudgment
from lexgraph.agents.evidence import EvidenceSet
from lexgraph.common.errors import BudgetExceededError, LexGraphError
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.verification.citations import CitationStatus, DecisionLookup, check_citations
from lexgraph.verification.support import SupportCheck, SupportingQuote, check_support
from lexgraph.workflows.model import StepContext


class AssertionStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"


_VERDICT_STATUS = {
    Verdict.SUPPORTED: AssertionStatus.SUPPORTED,
    Verdict.PARTIALLY_SUPPORTED: AssertionStatus.PARTIALLY_SUPPORTED,
    Verdict.NOT_SUPPORTED: AssertionStatus.UNSUPPORTED,
    Verdict.CONTRADICTED: AssertionStatus.CONTRADICTED,
    Verdict.INSUFFICIENT_EVIDENCE: AssertionStatus.UNSUPPORTED,
}


class QuoteResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    quote: str
    passed: bool
    match: str
    reason: str | None


class CitationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    raw: str
    kind: str
    status: CitationStatus
    issues: list[str]


class VerifiedAssertion(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    kind: str
    status: AssertionStatus
    support: list[QuoteResult]
    verifier_verdict: Verdict | None
    verifier_quotes: list[QuoteResult]
    verifier_rationale: str | None
    citations: list[CitationResult]
    issues: list[str]
    human_validated: bool = False  # only an approval gate decision can change this


def quote_results(checks: list[SupportCheck]) -> list[QuoteResult]:
    return [
        QuoteResult(
            evidence_id=c.evidence_id,
            quote=c.quote,
            passed=c.passed,
            match=c.match.status.value,
            reason=c.reference_error or c.match.detail or None,
        )
        for c in checks
    ]


async def citation_results(
    text: str, lookup: DecisionLookup
) -> tuple[list[CitationResult], list[str]]:
    results = [
        CitationResult(
            raw=c.citation.raw, kind=c.citation.kind.value, status=c.status, issues=list(c.issues)
        )
        for c in await check_citations(text, lookup)
    ]
    fine = (CitationStatus.VERIFIED, CitationStatus.NOT_AN_AUTHORITY)
    issues = [f"citation {r.raw!r}: {r.status.value}" for r in results if r.status not in fine]
    return results, issues


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    kind: str
    support: tuple[SupportingQuote, ...] = ()  # quotations offered by the claim's author


class AssertionVerifier:
    def __init__(self, gateway: ModelGateway, lookup: DecisionLookup) -> None:
        self._gateway = gateway
        self._lookup = lookup

    async def _judge(
        self, ctx: StepContext, claim: Claim, evidence: EvidenceSet
    ) -> tuple[VerifierJudgment | None, str | None]:
        """Run the independent verifier. Budget exhaustion propagates (it stops the run);
        any other model failure is returned as a reason and leads to UNVERIFIED."""
        prompt = self._gateway.prompts.render(
            "evidence_verifier", {"assertion": claim.text, "evidence": evidence.block()}
        )
        ctx.record(evidence.package(prompt, {"assertion": claim.text}))
        try:
            return await self._gateway.generate(prompt, VerifierJudgment, ctx.budget), None
        except BudgetExceededError:
            raise
        except LexGraphError as error:
            return None, f"verifier failed: {type(error).__name__}: {error}"

    async def verify(
        self, ctx: StepContext, claim: Claim, evidence: EvidenceSet
    ) -> VerifiedAssertion:
        """Verify a claim's own quoted support, then have the verifier judge that support."""
        support_checks = check_support(claim.support, evidence.registry, evidence.scope)
        citations, issues = await citation_results(claim.text, self._lookup)
        passed = [c for c in support_checks if c.passed]
        judgment: VerifierJudgment | None = None
        verifier_checks: list[SupportCheck] = []
        if not passed:
            status = AssertionStatus.UNSUPPORTED
            issues.append("no cited quotation verified against the supplied evidence")
        else:
            paragraphs = [evidence.registry.resolve(c.evidence_id).paragraph_id for c in passed]
            cited = evidence.subset(paragraphs)
            judgment, failure = await self._judge(ctx, claim, cited)
            status, verifier_checks = _combine(judgment, cited, issues, failure)
        return _result(
            claim,
            status,
            support=support_checks,
            judgment=judgment,
            verifier_checks=verifier_checks,
            citations=citations,
            issues=issues,
        )

    async def assess(
        self, ctx: StepContext, claim: Claim, evidence: EvidenceSet
    ) -> VerifiedAssertion:
        """Assess a third-party claim (no quoted support) against retrieved corpus evidence."""
        citations, issues = await citation_results(claim.text, self._lookup)
        judgment: VerifierJudgment | None = None
        checks: list[SupportCheck] = []
        if not evidence.passages:
            status = AssertionStatus.UNVERIFIED
            issues.append("no evidence was retrieved for this assertion")
        else:
            judgment, failure = await self._judge(ctx, claim, evidence)
            status, checks = _combine(judgment, evidence, issues, failure)
        return _result(
            claim,
            status,
            support=[],
            judgment=judgment,
            verifier_checks=checks,
            citations=citations,
            issues=issues,
        )


def _result(  # noqa: PLR0913 - assembles one immutable result from its computed parts
    claim: Claim,
    status: AssertionStatus,
    *,
    support: list[SupportCheck],
    judgment: VerifierJudgment | None,
    verifier_checks: list[SupportCheck],
    citations: list[CitationResult],
    issues: list[str],
) -> VerifiedAssertion:
    return VerifiedAssertion(
        text=claim.text,
        kind=claim.kind,
        status=status,
        support=quote_results(support),
        verifier_verdict=judgment.verdict if judgment else None,
        verifier_quotes=quote_results(verifier_checks),
        verifier_rationale=judgment.rationale if judgment else None,
        citations=citations,
        issues=issues,
    )


def _combine(
    judgment: VerifierJudgment | None, cited: EvidenceSet, issues: list[str], failure: str | None
) -> tuple[AssertionStatus, list[SupportCheck]]:
    if judgment is None:
        issues.append(failure or "verifier failed")
        return AssertionStatus.UNVERIFIED, []
    checks = check_support(judgment.quotes, cited.registry, cited.scope)
    positive = judgment.verdict in (Verdict.SUPPORTED, Verdict.PARTIALLY_SUPPORTED)
    if positive and not any(c.passed for c in checks):
        issues.append("verifier quotations did not verify; its verdict is not relied on")
        return AssertionStatus.UNVERIFIED, checks
    return _VERDICT_STATUS[judgment.verdict], checks
