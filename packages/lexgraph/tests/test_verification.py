from collections.abc import Mapping, Sequence
from datetime import date

import pytest

from lexgraph.documents.model import DocumentVersion
from lexgraph.evidence.registry import EvidenceRegistry
from lexgraph.verification.citations import (
    CitationStatus,
    DecisionRecord,
    check_citations,
)
from lexgraph.verification.quotes import QuoteStatus, verify_quotation
from lexgraph.verification.support import SupportingQuote, check_support

pytestmark = pytest.mark.anyio
SOURCE = (
    "The agency’s evaluation must be documented in sufficient detail to show that it was "
    "reasonable. Where the record does not contain such documentation, we cannot conclude "
    "that the evaluation was reasonable."
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class TestQuotations:
    def test_exact_and_normalized(self) -> None:
        exact = verify_quotation("must be documented in sufficient detail", SOURCE)
        assert exact.status is QuoteStatus.EXACT
        start, end = exact.matched_spans[0]
        assert SOURCE[start:end] == "must be documented in sufficient detail"
        typographic = verify_quotation('"The agency\'s  evaluation must be documented."', SOURCE)
        assert typographic.status is QuoteStatus.NORMALIZED
        start, end = typographic.matched_spans[0]
        assert SOURCE[start:end] == "The agency’s evaluation must be documented"

    def test_disclosed_omission(self) -> None:
        result = verify_quotation(
            "The agency's evaluation must be documented . . . to show that it was reasonable",
            SOURCE,
        )
        assert result.status is QuoteStatus.EDITED
        (omitted,) = result.omitted_spans
        assert SOURCE[omitted[0] : omitted[1]].strip() == "in sufficient detail"

    def test_disclosed_alterations(self) -> None:
        case = verify_quotation("[w]here the record does not contain such documentation", SOURCE)
        assert case.status is QuoteStatus.EDITED
        assert [SOURCE[s:e] for s, e in case.altered_spans] == ["W"]
        substitution = verify_quotation(
            "[the protester's] evaluation must be documented in sufficient detail", SOURCE
        )
        assert substitution.status is QuoteStatus.EDITED
        assert [SOURCE[s:e] for s, e in substitution.altered_spans] == ["The agency’s"]

    @pytest.mark.parametrize(
        "quote",
        [
            "the agency's evaluation must be documented",  # undisclosed case change
            "The evaluation must always be documented",  # fabricated wording
            "must be documented . . . the evaluation was unreasonable",  # changed meaning
            "where the record does not contain such documentation",  # unbracketed case change
        ],
    )
    def test_undisclosed_changes_fail(self, quote: str) -> None:
        assert verify_quotation(quote, SOURCE).status is QuoteStatus.NOT_FOUND

    @pytest.mark.parametrize("quote", ["", '""', "[agency] . . . [it]", "[a] . . . [b] the"])
    def test_unverifiable(self, quote: str) -> None:
        result = verify_quotation(quote, SOURCE)
        assert result.status is QuoteStatus.UNVERIFIABLE
        assert not result.verified

    def test_too_many_edits_is_unverifiable(self) -> None:
        quote = " . . . ".join(["The agency"] * 15)
        assert verify_quotation(quote, SOURCE).status is QuoteStatus.UNVERIFIABLE


class FakeLookup:
    """In-memory DecisionLookup (test double)."""

    def __init__(self, records: Sequence[DecisionRecord]) -> None:
        self._records = records

    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        return {d: [r for r in self._records if d in r.docket_numbers] for d in dockets}


BETA = DecisionRecord(
    "gao:b-900010", "gao:b-900010@" + "b" * 16, ("B-900010",), date(2025, 6, 9), "Beta"
)


class TestCitationChecks:
    async def test_statuses(self) -> None:
        text = (
            "Placeholder Analytics Corp., B-900010, June 9, 2025, 2025 CPD ¶ 12 at 3. Id. at 4. "
            "Other Co., B-900010, July 1, 2025. Missing Co., B-999999, Jan. 2, 2024. "
            "FAR 15.305(a). AR, Tab 2, RFP at 14."
        )
        checks = await check_citations(text, FakeLookup([BETA]))
        statuses = [c.status for c in checks]
        assert statuses == [
            CitationStatus.VERIFIED,
            CitationStatus.VERIFIED,
            CitationStatus.METADATA_MISMATCH,
            CitationStatus.NOT_IN_CORPUS,
            CitationStatus.OUTSIDE_CORPUS,
            CitationStatus.NOT_AN_AUTHORITY,
        ]
        assert checks[0].matches == (BETA,)
        assert "differs from corpus" in checks[2].issues[0]
        assert [c.acceptable for c in checks] == [True, True, False, False, False, True]

    async def test_unresolved_short_form_and_no_lookup_without_dockets(self) -> None:
        class NoCalls:
            async def find_dockets(
                self, dockets: Sequence[str]
            ) -> Mapping[str, list[DecisionRecord]]:
                raise AssertionError("lookup must not be called")  # pragma: no cover

        checks = await check_citations("Id. at 5.", NoCalls())
        assert [c.status for c in checks] == [CitationStatus.UNRESOLVED_SHORT_FORM]


class TestSupportContract:
    def test_scope_and_quote_checks(self, alpha_version: DocumentVersion) -> None:
        registry = EvidenceRegistry()
        registry.add(alpha_version)
        paragraph = next(p for p in alpha_version.paragraphs if "evaluation" in p.text)
        other = alpha_version.paragraphs[0]
        words = paragraph.text.split()
        genuine = " ".join(words[:8])
        checks = check_support(
            [
                SupportingQuote(evidence_id=paragraph.paragraph_id, quote=genuine),
                SupportingQuote(
                    evidence_id=paragraph.paragraph_id, quote="The agency always wins."
                ),
                SupportingQuote(evidence_id=other.paragraph_id, quote=other.text),
                SupportingQuote(evidence_id="synthetic:made-up@0000000000000000#p1", quote="x"),
            ],
            registry,
            frozenset({paragraph.paragraph_id}),
        )
        assert [c.passed for c in checks] == [True, False, False, False]
        assert checks[1].match.status is QuoteStatus.NOT_FOUND
        assert checks[2].reference_error == "not in supplied evidence scope"
        assert checks[3].reference_error is not None
