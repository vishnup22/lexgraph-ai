"""Assertion verification: deterministic checks first, then an independent model verifier,
combined by fixed rules. Agreement between models is never treated as proof (principle 11):
a model verdict counts only if the verifier's own quotations verify deterministically.

Evidence integrity (do the cited quotations exist, verbatim, in the supplied evidence?) is
kept apart from the semantic verdict (does that evidence support the assertion?). Final
status rules (applied in order):
1. No quotation is given                                   -> UNSUPPORTED (no evidence).
2. Any cited quotation fails integrity (fabricated, misquoted, unverifiable or out of the
   supplied evidence scope)                                -> INTEGRITY_FAILURE. This is
   not a verdict on the proposition, which may still be true; it means the assertion's
   cited support cannot be relied on. A genuine quotation never rescues it, and the
   verifier is not asked.
3. Any cited quotation alters or truncates its source in a way software cannot judge
   (``verification.quotes.NEEDS_REVIEW``)                 -> UNVERIFIED (attorney review).
4. Verifier failed (invalid output, call error)           -> UNVERIFIED.
5. Verifier says supported, partially supported or contradicted, but gives no quotation,
   or any quotation it gives fails to verify               -> UNVERIFIED. A model never
   labels an assertion false (or true) on its say-so alone; "not supported" and
   "insufficient evidence" need no quotation (absence cannot be quoted), but any
   quotation offered for them must verify.
6. Otherwise the verifier's verdict maps to the status.
7. A SUPPORTED or PARTIALLY_SUPPORTED result is lowered to UNVERIFIED when
   a. no verified quotation (the author's or the verifier's) is substantial: a whole
      source sentence or at least ``MIN_SUPPORT_WORDS`` words. A short exact fragment
      still verifies as a quotation, but cannot establish support on its own; or
   b. any authority cited in the assertion is not confirmed in the corpus (not found,
      outside the corpus, unresolved short form, or a name or date that differs from or
      cannot be matched to the record).
   These checks never raise a status.
"""

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from lexgraph.agents.contracts import Verdict, VerifierJudgment
from lexgraph.agents.evidence import EvidenceSet
from lexgraph.common.errors import (
    AuthorizationError,
    BudgetExceededError,
    LexGraphError,
    RunCancelledError,
)
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.verification.citations import (
    ACCEPTABLE,
    CitationStatus,
    DecisionLookup,
    check_citations,
)
from lexgraph.verification.quotes import NEEDS_REVIEW
from lexgraph.verification.support import SupportCheck, SupportingQuote, check_support
from lexgraph.workflows.model import StepContext


class AssertionStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"
    INTEGRITY_FAILURE = "integrity_failure"  # cited support failed checks; no verdict


MIN_SUPPORT_WORDS = 8
_VERDICT_STATUS = {
    Verdict.SUPPORTED: AssertionStatus.SUPPORTED,
    Verdict.PARTIALLY_SUPPORTED: AssertionStatus.PARTIALLY_SUPPORTED,
    Verdict.NOT_SUPPORTED: AssertionStatus.UNSUPPORTED,
    Verdict.CONTRADICTED: AssertionStatus.CONTRADICTED,
    Verdict.INSUFFICIENT_EVIDENCE: AssertionStatus.UNSUPPORTED,
}
_POSITIVE = (AssertionStatus.SUPPORTED, AssertionStatus.PARTIALLY_SUPPORTED)
# Verdicts that assert something about the evidence and so must quote it.
_QUOTED_VERDICTS = frozenset({Verdict.SUPPORTED, Verdict.PARTIALLY_SUPPORTED, Verdict.CONTRADICTED})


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
    issues = [
        f"citation {r.raw!r}: {r.status.value}" for r in results if r.status not in ACCEPTABLE
    ]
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
        await ctx.checkpoint()  # outside the try: revocation stops the run
        try:
            judgment = self._gateway.generate(prompt, VerifierJudgment, ctx.budget)
            return await ctx.guarded(judgment), None
        except (BudgetExceededError, AuthorizationError, RunCancelledError):
            raise  # these stop the run; never recorded as a verifier failure
        except LexGraphError as error:
            return None, f"verifier failed: {type(error).__name__}: {error}"

    async def verify(
        self, ctx: StepContext, claim: Claim, evidence: EvidenceSet
    ) -> VerifiedAssertion:
        """Verify a claim's own quoted support, then have the verifier judge that support."""
        support_checks = check_support(claim.support, evidence.registry, evidence.scope)
        citations, issues = await citation_results(claim.text, self._lookup)
        judgment: VerifierJudgment | None = None
        verifier_checks: list[SupportCheck] = []
        status = _support_status(support_checks, issues)
        if status is None:
            paragraphs = [
                evidence.registry.resolve(c.evidence_id).paragraph_id for c in support_checks
            ]
            cited = evidence.subset(paragraphs)
            judgment, failure = await self._judge(ctx, claim, cited)
            status, verifier_checks = _combine(judgment, cited, issues, failure)
        return _result(
            claim,
            _positive_gate(status, support_checks + verifier_checks, citations, issues),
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
            _positive_gate(status, checks, citations, issues),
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


def _support_status(checks: list[SupportCheck], issues: list[str]) -> AssertionStatus | None:
    """The status fixed by the author's own quotations, or None if the verifier must judge."""
    if not checks:
        issues.append("no quotation was cited in support")
        return AssertionStatus.UNSUPPORTED
    failed = [c for c in checks if not c.passed]
    review = [c for c in failed if c.reference_error is None and c.match.status in NEEDS_REVIEW]
    rejected = len(failed) - len(review)
    if rejected:
        issues.append(
            f"{rejected} of {len(checks)} cited quotations failed integrity checks (fabricated,"
            " misquoted or outside the supplied evidence); the cited support is not relied on."
            " This is not a finding that the assertion is false."
        )
        return AssertionStatus.INTEGRITY_FAILURE
    if review:
        issues.append(
            f"{len(review)} cited quotation(s) alter or truncate the source; an attorney must"
            " review them before the assertion is relied on"
        )
        return AssertionStatus.UNVERIFIED
    return None


def _substantial(check: SupportCheck) -> bool:
    return check.passed and (
        check.match.whole_sentence or len(check.quote.split()) >= MIN_SUPPORT_WORDS
    )


def _positive_gate(
    status: AssertionStatus,
    checks: list[SupportCheck],
    citations: list[CitationResult],
    issues: list[str],
) -> AssertionStatus:
    """A positive status needs substantial quoted evidence and confirmed authorities."""
    if status not in _POSITIVE:
        return status
    if not any(_substantial(c) for c in checks):
        issues.append(
            "the verified quotations are too short to establish support on their own (each is"
            f" under {MIN_SUPPORT_WORDS} words and less than a whole sentence); the verdict"
            " is not relied on"
        )
        return AssertionStatus.UNVERIFIED
    if any(c.status not in ACCEPTABLE for c in citations):
        issues.append(
            "a cited authority is not confirmed in the corpus; the verdict is not relied on"
        )
        return AssertionStatus.UNVERIFIED
    return status


def _combine(
    judgment: VerifierJudgment | None, cited: EvidenceSet, issues: list[str], failure: str | None
) -> tuple[AssertionStatus, list[SupportCheck]]:
    if judgment is None:
        issues.append(failure or "verifier failed")
        return AssertionStatus.UNVERIFIED, []
    checks = check_support(judgment.quotes, cited.registry, cited.scope)
    needs_quotes = judgment.verdict in _QUOTED_VERDICTS
    if not all(c.passed for c in checks) or (needs_quotes and not checks):
        issues.append(
            "verifier quotations were missing or did not all verify; its verdict is not relied on"
        )
        return AssertionStatus.UNVERIFIED, checks
    return _VERDICT_STATUS[judgment.verdict], checks
