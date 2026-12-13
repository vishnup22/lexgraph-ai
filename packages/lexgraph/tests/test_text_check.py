"""Deterministic text check (LEX-007) on SYNTHETIC fixtures, with an in-memory lookup: no
database and no model. The adversarial brief's documented statuses are in
``adversarial_expected.json``."""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from lexgraph.citations.extract import extract_citations
from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import (
    DataClassification,
    DocumentMetadata,
    DocumentVersion,
    Provenance,
)
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.verification.citations import (
    CitationCheck,
    CitationStatus,
    DecisionRecord,
    check_citations,
)
from lexgraph.verification.text_check import (
    MAX_QUOTATIONS,
    MAX_TEXT_CHARS,
    QuotationStatus,
    attribute,
    check_text,
    find_quotations,
)

pytestmark = pytest.mark.anyio
FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"


def _version(name: str, key: str, title: str, decided: date) -> DocumentVersion:
    raw = (FIXTURES / name).read_text(encoding="utf-8")
    source = SourceDocument(
        source_key=key,
        raw_text=raw,
        metadata=DocumentMetadata(
            title=title,
            tribunal="GAO",
            jurisdiction="US-federal",
            document_type="decision",
            decision_date=decided,
            docket_numbers=(key,),
        ),
        provenance=Provenance(
            source_system="synthetic",
            source_url=None,
            acquired_at=datetime(2026, 12, 8, tzinfo=UTC),
            acquisition_method="fixture",
            license="CC0-1.0",
            raw_sha256=sha256_text(raw),
            is_synthetic=True,
        ),
        classification=DataClassification.PUBLIC,
    )
    outcome = normalize_source(source)
    assert isinstance(outcome, AcceptedDocument)
    return outcome.version


VERSIONS = [
    _version(
        "decision_alpha.txt", "B-900001.2", "Example Systems Integration, LLC", date(2026, 3, 3)
    ),
    _version(
        "decision_beta.txt", "B-900010", "Placeholder Analytics Corporation", date(2025, 6, 9)
    ),
]


class Lookup:
    """MOCK snapshot lookup over VERSIONS."""

    def __init__(self, versions: Sequence[DocumentVersion]) -> None:
        self.versions = versions

    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        found: dict[str, list[DecisionRecord]] = {}
        for v in self.versions:
            record = DecisionRecord(
                v.document_id,
                v.version_id,
                v.metadata.docket_numbers,
                v.metadata.decision_date,
                v.metadata.title,
            )
            for docket in v.metadata.docket_numbers:
                if docket in dockets:
                    found.setdefault(docket, []).append(record)
        return found


def _loader(
    versions: Sequence[DocumentVersion],
) -> Callable[[Sequence[str]], Awaitable[list[DocumentVersion]]]:
    async def load(ids: Sequence[str]) -> list[DocumentVersion]:
        return [v for v in versions if v.version_id in ids]

    return load


async def test_every_adversarial_fixture_gets_its_documented_status() -> None:
    text = (FIXTURES / "adversarial_brief.txt").read_text(encoding="utf-8")
    expected = json.loads((FIXTURES / "adversarial_expected.json").read_text(encoding="utf-8"))
    result = await check_text(text, Lookup(VERSIONS), _loader(VERSIONS))
    assert [(c.citation.raw, c.status.value) for c in result.citations] == [
        (e["raw"], e["status"]) for e in expected["citations"]
    ]
    assert len(result.quotations) == len(expected["quotations"])
    for got, want in zip(result.quotations, expected["quotations"], strict=True):
        assert got.quote.startswith(want["starts"]), (got.quote, want["case"])
        assert got.status.value == want["status"], want["case"]
        if "match" in want:
            assert got.match is not None
            assert got.match.value == want["match"]
        assert text[got.start : got.end] == got.quote  # offsets index the checked text
    assert result.quotations_not_checked == 0
    verified = [q for q in result.quotations if q.status is QuotationStatus.VERIFIED]
    assert all(q.paragraph_id for q in verified)
    misattributed = result.quotations[1]
    assert misattributed.detail == "no exact or normalized match"


def test_a_quotation_before_a_citation_is_not_read_as_its_case_name() -> None:
    """Regression (LEX-007): the quoted sentence was read as part of the stated name."""
    text = '"An agency must act reasonably." Placeholder Analytics Corp., B-900010, June 9, 2025.'
    (citation,) = extract_citations(text)
    assert citation.raw.startswith("B-900010")


async def test_citation_names_after_quotations_are_confirmed() -> None:
    text = "It held: “The protest is denied.” Placeholder Analytics Corp., B-900010, June 9, 2025."
    (check,) = await check_citations(text, Lookup(VERSIONS))
    assert check.status is CitationStatus.VERIFIED


def test_quotations_are_paired_within_paragraphs() -> None:
    """Review regression: a quotation wrapping onto a new line shifted every later pair."""
    text = (
        'held "the protester\nwas untimely filed" Acme Corp., B-900010, at 2. Later the '
        'board said "a second quote is right here" Beta, B-900011.\n\n'
        "Curly \u201cquoted words in curly marks\u201d only.\n\n"
        'An "unterminated quotation of words. Acme, B-900010.'
    )
    quotes, unpaired = find_quotations(text)
    assert [q.text for q in quotes] == [
        "the protester\nwas untimely filed",
        "a second quote is right here",
        "quoted words in curly marks",
    ]
    assert unpaired == 1  # the last paragraph's quotation is reported, not guessed at


def _attributed(text: str) -> list[str | None]:
    checks = [CitationCheck(c, CitationStatus.VERIFIED) for c in extract_citations(text)]
    found = [attribute(text, q, checks) for q in find_quotations(text)[0]]
    return [c.citation.raw.split(",")[0] if c else None for c in found]


def test_attribution_follows_the_fixed_rules() -> None:
    # 1. An enclosing parenthetical wins over a later citation (review regression).
    text = (
        'Acme Corp., B-900010 (stating "the agency must evaluate all proposals"); '
        "see also Beta Corp., B-900001.2."
    )
    assert _attributed(text) == ["B-900010"]
    # 2. The first citation after it, in the same sentence.
    assert _attributed('It held "the agency must evaluate all proposals." Acme, B-900010.') == [
        "B-900010"
    ]
    # 3. The last citation before it, in the same sentence.
    assert _attributed('Acme, B-900010, held that "the agency must evaluate all proposals".') == [
        "B-900010"
    ]
    # Otherwise unattributed: never a citation from another sentence (review regression).
    text = 'B-900001.2, at 4. Then "a later quotation of words" with none. Later, B-900010.'
    assert _attributed(text) == [None]


async def test_limits_are_enforced_and_reported() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        await check_text("x" * (MAX_TEXT_CHARS + 1), Lookup(VERSIONS), _loader(VERSIONS))
    text = " ".join('"one two three four"' for _ in range(MAX_QUOTATIONS + 7))
    result = await check_text(text, Lookup(VERSIONS), _loader(VERSIONS))
    assert len(result.quotations) == MAX_QUOTATIONS
    assert result.quotations_not_checked == 7


async def test_a_cited_decision_without_text_is_not_reported_as_verified() -> None:
    empty = [v.model_copy(update={"paragraphs": ()}) for v in VERSIONS]
    text = '"The protest is denied by our Office." Placeholder Analytics Corp., B-900010.'
    (quote,) = (await check_text(text, Lookup(empty), _loader(empty))).quotations
    assert quote.status is QuotationStatus.SOURCE_UNAVAILABLE  # review: never NOT_FOUND
    assert "has no text" in quote.detail
    # The decision exists in the lookup but its text cannot be loaded (e.g. not PUBLIC).
    (quote,) = (await check_text(text, Lookup(VERSIONS), _loader([]))).quotations
    assert quote.status is QuotationStatus.SOURCE_UNAVAILABLE


async def test_quotations_that_could_not_be_compared_are_not_reported_as_wrong() -> None:
    """Review regressions: unverifiable quotations, and citations partly outside the corpus."""
    edited = (
        '"[t]he [agency] . . . [must] . . . [consider] . . . [all] . . . [factors]" '
        "Placeholder Analytics Corporation, B-900010, June 9, 2025."
    )
    (quote,) = (await check_text(edited, Lookup(VERSIONS), _loader(VERSIONS))).quotations
    assert quote.status is QuotationStatus.UNVERIFIABLE
    partly = (
        '"the agency unreasonably excluded the proposal from the competition" '
        "Placeholder Analytics Corporation, B-900010, B-999999, June 9, 2025."
    )
    result = await check_text(partly, Lookup(VERSIONS), _loader(VERSIONS))
    assert result.citations[0].status is CitationStatus.NOT_IN_CORPUS
    assert result.quotations[0].status is QuotationStatus.SOURCE_UNAVAILABLE
