"""Deterministic contract for model-cited support: (evidence id, verbatim quotation) pairs.

A pair passes only if the evidence id resolves to stored text *within the evidence scope
supplied to the model* and the quotation verifies against that exact text, read in the
context of its whole paragraph (``verification.quotes``). Failures are
reported per pair with a reason; nothing is repaired or re-targeted to a different passage.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.evidence.registry import EvidenceRegistry
from lexgraph.verification.quotes import QuoteMatch, QuoteStatus, verify_quotation


class SupportingQuote(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_id: str = Field(min_length=1, max_length=300)
    quote: str = Field(min_length=1, max_length=4000)


@dataclass(frozen=True, slots=True)
class SupportCheck:
    evidence_id: str
    quote: str
    match: QuoteMatch
    reference_error: str | None = None

    @property
    def passed(self) -> bool:
        return self.reference_error is None and self.match.verified


def check_support(
    quotes: Sequence[SupportingQuote], registry: EvidenceRegistry, scope: frozenset[str]
) -> list[SupportCheck]:
    checks: list[SupportCheck] = []
    for item in quotes:
        reference = registry.check_references([item.evidence_id], scope)
        if not reference.all_valid:
            reason = reference.rejected[0].reason
            checks.append(
                SupportCheck(
                    item.evidence_id,
                    item.quote,
                    QuoteMatch(QuoteStatus.NOT_FOUND, detail="evidence rejected"),
                    reason,
                )
            )
            continue
        span = reference.accepted[0]
        paragraph = registry.resolve(span.paragraph_id)  # sentence context: whole paragraph
        match = verify_quotation(
            item.quote,
            span.text,
            paragraph=paragraph.text,
            offset=span.raw_start - paragraph.raw_start,
        )
        checks.append(SupportCheck(item.evidence_id, item.quote, match))
    return checks
