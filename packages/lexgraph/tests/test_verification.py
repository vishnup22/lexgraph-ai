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
DECISION = (
    "The protest is denied. The agency did not act reasonably in excluding the offer, unless "
    "the record shows otherwise. The awardee recieved the notice."
)
TERMS = (
    "The agency shall pay $2.5 million within 30 days of award. Offerors must be small "
    "businesses, except as provided in section 4. The award was made on March 3, 2025, to the "
    "lowest-priced offeror. The contract covers twelve sites only if funded. The protester "
    "argues that the evaluation was reasonable. We disagree that the agency acted reasonably."
)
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
        """LEX-001 second pass: an interior omission was EDITED (verified) when it removed no
        listed word. No word list proves meaning is preserved, so every interior omission is
        now ALTERED: located, the omitted text reported, routed to attorney review."""
        result = verify_quotation(
            "The agency's evaluation must be documented . . . to show that it was reasonable",
            SOURCE,
        )
        assert result.status is QuoteStatus.ALTERED
        assert not result.verified
        (omitted,) = result.omitted_spans
        assert SOURCE[omitted[0] : omitted[1]].strip() == "in sufficient detail"
        assert "'in sufficient detail'" in result.detail

    def test_disclosed_alterations(self) -> None:
        # A whole sentence (a partial one would leave out "cannot" and be TRUNCATED).
        case = verify_quotation(
            "[w]here the record does not contain such documentation, we cannot conclude that"
            " the evaluation was reasonable.",
            SOURCE,
        )
        assert case.status is QuoteStatus.EDITED
        assert [SOURCE[s:e] for s, e in case.altered_spans] == ["W"]
        # LEX-001 F1: this substitution changes whose evaluation is described. It used to be
        # EDITED (verified); it is now ALTERED: located and reported, but never verified.
        substitution = verify_quotation(
            "[the protester's] evaluation must be documented in sufficient detail", SOURCE
        )
        assert substitution.status is QuoteStatus.ALTERED
        assert not substitution.verified
        assert [SOURCE[s:e] for s, e in substitution.altered_spans] == ["The agency’s"]
        assert "differ from the source" in substitution.detail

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

    @pytest.mark.parametrize(
        ("quote", "risk"),
        [
            ("The protest is [sustained].", "bracketed text"),  # reverses the outcome
            ("[the protester] did not act reasonably", "bracketed text"),  # changes the actor
            ("The agency did . . . act reasonably in excluding the offer", "'not'"),
            ("excluding the offer . . . the record shows otherwise", "'unless'"),
            ("The agency did not act [un]reasonably", "bracketed text"),  # inserted prefix
            # LEX-001 second pass: any interior omission, whatever it removes.
            ("The agency did not act reasonably . . . the offer", "'in excluding'"),
        ],
    )
    def test_meaning_changing_edits_are_altered_not_verified(self, quote: str, risk: str) -> None:
        """LEX-001 F1 (adversarial): every one of these used to verify as EDITED."""
        result = verify_quotation(quote, DECISION)
        assert result.status is QuoteStatus.ALTERED
        assert not result.verified
        assert risk in result.detail

    @pytest.mark.parametrize(
        "quote",
        [
            # LEX-001 second pass: the partial sentences these cases used ("[T]he agency did
            # not act reasonably") leave out "unless the record shows otherwise" and are now
            # TRUNCATED, so the legitimate practices are shown on whole sentences.
            "[T]he agency did not act reasonably in excluding the offer, unless the record"
            " shows otherwise.",  # capitalization change of one letter
            "[the agency] did not act reasonably in excluding the offer, unless the record"
            " shows otherwise",  # bracketed words only change case
            "The awardee recieved [sic] the notice",  # error in the source marked, not fixed
            ". . . recieved [sic] the notice.",  # leading ellipsis, nothing qualifying left out
            "The protest is denied",  # whole sentence without its final period
        ],
    )
    def test_legitimate_quotation_practice_still_verifies(self, quote: str) -> None:
        result = verify_quotation(quote, DECISION)
        assert result.status in (QuoteStatus.EDITED, QuoteStatus.EXACT), result.detail
        assert result.verified
        assert result.whole_sentence is not quote.startswith(". . .")  # "The awardee" left out

    @pytest.mark.parametrize(
        ("quote", "status", "left_out"),
        [
            # Interior omissions: the omitted text is reported, whatever it is.
            ("The agency shall pay . . . within 30 days", QuoteStatus.ALTERED, "'$2.5 million'"),
            ("The award was made . . . to the lowest-priced offeror", QuoteStatus.ALTERED, "2025"),
            ("Offerors must be . . . businesses", QuoteStatus.ALTERED, "'small'"),
            # Exact fragments whose sentence goes on with a qualification they leave out.
            ("The agency shall pay $2.5 million", QuoteStatus.TRUNCATED, "'3'"),
            ("Offerors must be small businesses", QuoteStatus.TRUNCATED, "'except'"),
            ("to the lowest-priced offeror", QuoteStatus.TRUNCATED, "'March'"),
            ("The contract covers twelve sites", QuoteStatus.TRUNCATED, "'only'"),
            ("within 30 days of award", QuoteStatus.TRUNCATED, "'$'"),
            # Final review: a party's argument or a rejected proposition is not a holding.
            ("the evaluation was reasonable", QuoteStatus.TRUNCATED, "'argues'"),
            ("the agency acted reasonably", QuoteStatus.TRUNCATED, "'disagree'"),
        ],
    )
    def test_omitted_amounts_dates_and_conditions_need_review(
        self, quote: str, status: QuoteStatus, left_out: str
    ) -> None:
        """LEX-001 second pass (adversarial): each of these verified before."""
        result = verify_quotation(quote, TERMS)
        assert result.status is status
        assert not result.verified
        assert left_out in result.detail

    @pytest.mark.parametrize(
        "quote",
        [
            "The agency shall pay $2.5 million within 30 days of award.",
            "Offerors must be small businesses, except as provided in section 4",
            ". . . the contract covers twelve sites only if funded.",
        ],
    )
    def test_quotations_keeping_their_qualifications_verify(self, quote: str) -> None:
        result = verify_quotation(quote.replace(". . . the", ". . . [T]he"), TERMS)
        assert result.verified, result.detail

    def test_narrow_evidence_span_cannot_hide_the_sentence(
        self, alpha_version: DocumentVersion
    ) -> None:
        """Citing a character span that covers exactly the quoted words still reads the
        sentence from the whole paragraph."""
        paragraph = next(p for p in alpha_version.paragraphs if "We recommend" in p.text)
        quote = "We recommend that the agency reevaluate proposals"
        start = paragraph.text.index(quote)
        registry = EvidenceRegistry()
        registry.add(alpha_version)
        narrow = f"{paragraph.paragraph_id}:{start}-{start + len(quote)}"
        (check,) = check_support(
            [SupportingQuote(evidence_id=narrow, quote=quote)],
            registry,
            frozenset({paragraph.paragraph_id}),
        )
        assert check.reference_error is None
        assert check.match.status is QuoteStatus.TRUNCATED
        assert "'unless'" in check.match.detail
        assert not check.passed

    @pytest.mark.parametrize(
        ("source", "left_out"),
        [
            ("Except as stated in Smith v. United States, the agency must consider price.", "Exc"),
            ("The agency must consider price, per Smith v. Jones, unless told otherwise.", "unl"),
            ("Unless Acme Corp. Agrees, the agency must consider price.", "Unless"),
            ("Except under 41 U.S.C. Chapter 33, the agency must consider price.", "Exc"),
            ("The agency must consider price, says Int\u2019l. Trade, only if asked.", "only"),
        ],
    )
    def test_an_abbreviation_does_not_end_the_sentence(self, source: str, left_out: str) -> None:
        """LEX-012 review: the period of "v." hid the sentence's condition or exception."""
        result = verify_quotation("agency must consider price", source)
        assert result.status is QuoteStatus.TRUNCATED
        assert left_out in result.detail

    def test_a_sentence_after_a_citation_is_still_its_own(self) -> None:
        source = "The claim is not timely. Id. The protest is sustained. No costs are awarded."
        assert verify_quotation("The protest is sustained.", source).whole_sentence

    def test_insertion_that_fits_nowhere_is_not_found(self) -> None:
        result = verify_quotation("The protest is [not] denied", DECISION)
        assert result.status is QuoteStatus.NOT_FOUND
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


# LEX-001 F4: the record's title is the case name the citations below state. It used to be
# "Beta", which passed only because case names were never compared.
BETA = DecisionRecord(
    "gao:b-900010",
    "gao:b-900010@" + "b" * 16,
    ("B-900010",),
    date(2025, 6, 9),
    "Placeholder Analytics Corp.",
)
RECON = DecisionRecord(
    "gao:b-900010.1",
    "gao:b-900010.1@" + "c" * 16,
    ("B-900010.1",),
    date(2025, 9, 1),
    "Placeholder Analytics Corporation--Reconsideration",
)
PARTIES = DecisionRecord(
    "gao:b-900020",
    "gao:b-900020@" + "d" * 16,
    ("B-900020",),
    date(2025, 10, 1),
    "Matter of: Alpha Works, Inc.; Beta Builders LLC",
)
ALPHA = DecisionRecord(
    "gao:b-900001.2",
    "gao:b-900001.2@" + "a" * 16,
    ("B-900001.2",),
    date(2026, 3, 3),
    "Matter of: Example Systems Integration, LLC (SYNTHETIC)",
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
            CitationStatus.NAME_MISMATCH,  # "Other Co." is not the record's name (F4)
            CitationStatus.NOT_IN_CORPUS,
            CitationStatus.OUTSIDE_CORPUS,
            CitationStatus.NOT_AN_AUTHORITY,
        ]
        assert checks[0].matches == (BETA,)
        assert "cited name 'Other Co.' differs" in checks[2].issues[0]
        assert "cited date 2025-07-01 differs from corpus" in checks[2].issues[1]
        assert [c.acceptable for c in checks] == [True, True, False, False, False, True]

    async def test_date_mismatch_with_correct_name(self) -> None:
        text = "Placeholder Analytics Corp., B-900010, July 1, 2025."
        (check,) = await check_citations(text, FakeLookup([BETA]))
        assert check.status is CitationStatus.METADATA_MISMATCH
        assert not check.acceptable

    @pytest.mark.parametrize(
        ("text", "status"),
        [
            ("Wrong Name Inc., B-900010, June 9, 2025.", CitationStatus.NAME_MISMATCH),
            # LEX-001 second pass: dropping the entity designator may still name the record,
            # so it is NAME_AMBIGUOUS (reviewed, not accepted) rather than NAME_MISMATCH.
            ("See Placeholder Analytics, B-900010.", CitationStatus.NAME_AMBIGUOUS),
            ("Analytics Corp., B-900010.", CitationStatus.NAME_MISMATCH),  # partial name
            ("Placeholder Analytics Corp., B-900010, June 9, 2025.", CitationStatus.VERIFIED),
            ("See *Placeholder Analytics Corp.*, B-900010.", CitationStatus.VERIFIED),
            ("Matter of Placeholder Analytics Corp., B-900010.", CitationStatus.VERIFIED),
            ("See, e.g., B-900010.", CitationStatus.VERIFIED),  # no name stated
            ("As held in B-900010, the record governs.", CitationStatus.VERIFIED),
            ("Example Systems Integration, LLC, B-900001.2.", CitationStatus.VERIFIED),
            ("Example Systems, B-900001.2.", CitationStatus.NAME_MISMATCH),
            # Standard entity abbreviations are the same name, in either direction.
            ("Placeholder Analytics Corporation, B-900010.", CitationStatus.VERIFIED),
            ("Example Sys. Integration, L.L.C., B-900001.2.", CitationStatus.VERIFIED),
            ("Placeholder Analytics Corp.--Recon., B-900010.1.", CitationStatus.VERIFIED),
        ],
    )
    async def test_case_name_identity(self, text: str, status: CitationStatus) -> None:
        """LEX-001 F4: a citation naming the wrong case is not verified."""
        (check,) = await check_citations(text, FakeLookup([BETA, ALPHA, RECON]))
        assert check.status is status
        assert check.acceptable is (status is CitationStatus.VERIFIED)
        if status is CitationStatus.NAME_MISMATCH:
            assert "differs from the corpus title" in check.issues[0]
        if status is CitationStatus.NAME_AMBIGUOUS:
            assert "is not confirmed by the corpus title" in check.issues[0]

    @pytest.mark.parametrize(
        ("text", "status"),
        [
            # A longer, different name that merely ends with the record's name (adversarial).
            ("Alpha Placeholder Analytics Corp., B-900010.", CitationStatus.NAME_AMBIGUOUS),
            (
                "Unrelated Holdings v. Placeholder Analytics Corp., B-900010.",
                CitationStatus.NAME_AMBIGUOUS,
            ),
            ("Bank of Placeholder Analytics Corp., B-900010.", CitationStatus.NAME_AMBIGUOUS),
            ("Alpha and Placeholder Analytics Corp., B-900010.", CitationStatus.NAME_AMBIGUOUS),
            ("Placeholder Corp., B-900010.", CitationStatus.NAME_MISMATCH),  # different firm
            # The name starts after a signal, preposition, comma or sentence boundary.
            ("In Placeholder Analytics Corp., B-900010, GAO sustained.", CitationStatus.VERIFIED),
            ("GAO relied on Placeholder Analytics Corp., B-900010.", CitationStatus.VERIFIED),
            ("Similarly, Placeholder Analytics Corp., B-900010.", CitationStatus.VERIFIED),
            ("It was reasonable. Placeholder Analytics Corp., B-900010.", CitationStatus.VERIFIED),
            # Non-standard abbreviation or a different entity designator: possible, unconfirmed.
            ("Placeholder Anlytcs. Corp., B-900010.", CitationStatus.NAME_AMBIGUOUS),
            ("Placeholder Analytics Inc., B-900010.", CitationStatus.NAME_AMBIGUOUS),
            # One party of a multi-party title.
            ("Beta Builders LLC, B-900020.", CitationStatus.VERIFIED),
            ("Alpha Works, Inc., B-900020.", CitationStatus.VERIFIED),
            ("Gamma Beta Builders LLC, B-900020.", CitationStatus.NAME_AMBIGUOUS),
            # A real docket never vouches for a made-up one cited with it (final review).
            ("Placeholder Analytics Corp., B-900010, B-999999.", CitationStatus.NOT_IN_CORPUS),
            # ... nor does it lend its name to another case's docket.
            ("Placeholder Analytics Corp., B-900010, B-900020.", CitationStatus.NAME_MISMATCH),
        ],
    )
    async def test_case_name_must_be_the_whole_name(
        self, text: str, status: CitationStatus
    ) -> None:
        """LEX-001 second pass: a suffix match no longer verifies a longer, different name."""
        (check,) = await check_citations(text, FakeLookup([BETA, PARTIES]))
        assert check.status is status, check.issues
        assert check.acceptable is (status is CitationStatus.VERIFIED)

    async def test_short_form_inherits_name_mismatch(self) -> None:
        text = "Wrong Name Inc., B-900010. Id. at 4."
        checks = await check_citations(text, FakeLookup([BETA]))
        assert [c.status for c in checks] == [CitationStatus.NAME_MISMATCH] * 2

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
        genuine = paragraph.text  # one whole sentence (a fragment could be TRUNCATED)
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
