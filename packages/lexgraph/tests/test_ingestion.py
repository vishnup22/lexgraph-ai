from collections.abc import Callable
from datetime import date

import pytest

from lexgraph.citations.patterns import CitationKind as K
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification, ParagraphKind
from lexgraph.ingestion.pipeline import (
    AcceptedDocument,
    QuarantinedDocument,
    QuarantineReason,
    RejectedDocument,
    normalize_source,
)

SourceFactory = Callable[..., SourceDocument]

# Hand-labeled expectation for the SYNTHETIC fixture, written from reading the fixture text,
# not from extractor output: (kind, key, pinpoint, region) in document order.
GOLDEN_ALPHA = [
    (K.GAO_DECISION, "gao:b-900001.2", None, "body"),
    (K.FAR, "far:15", None, "body"),
    (K.RECORD, "record:AR/tab-2", "14", "body"),
    (K.RECORD, "record:COS", "3", "body"),
    (K.ID, "record:COS", "4", "body"),
    (K.GAO_DECISION, "gao:b-900010", "4", "body"),
    (K.ID, "gao:b-900010", "5", "body"),
    (K.FAR, "far:15.305(a)", None, "body"),
    (K.FAR, "far:15.308", None, "body"),
    (K.USC, "usc:31/3554(b)(1)", None, "body"),
    (K.REPORTER, "rptr:fed-cl/123/456", "460", "body"),
    (K.REPORTER, "rptr:f3d/789/1012", None, "body"),
    (K.RECORD, "record:Supp. COS", "2", "body"),
    (K.RECORD, "record:AR/tab-3", "1", "footnote 1"),
    (K.ID, None, None, "footnote 2"),
    (K.GAO_DECISION, "gao:b-900020", None, "footnote 2"),
]


def _accepted(source: SourceDocument) -> AcceptedDocument:
    outcome = normalize_source(source)
    assert isinstance(outcome, AcceptedDocument), outcome
    return outcome


class TestAccepted:
    def test_fixture_citations_match_hand_labels(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        accepted = _accepted(make_source(alpha_text))
        paragraphs = {p.paragraph_id: p for p in accepted.version.paragraphs}

        def region(paragraph_id: str) -> str:
            para = paragraphs[paragraph_id]
            is_footnote = para.kind is ParagraphKind.FOOTNOTE
            return f"footnote {para.footnote_number}" if is_footnote else "body"

        found = [
            (o.citation.kind, o.citation.key, o.citation.pinpoint, region(o.paragraph_id))
            for o in accepted.citations
        ]
        assert found == GOLDEN_ALPHA

    def test_occurrence_offsets_and_antecedents_are_document_level(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        accepted = _accepted(make_source(alpha_text))
        raw = accepted.version.raw_text
        for occurrence in accepted.citations:
            citation = occurrence.citation
            assert raw[citation.start : citation.end] == citation.raw
            paragraph = next(
                p for p in accepted.version.paragraphs if p.paragraph_id == occurrence.paragraph_id
            )
            assert paragraph.start <= citation.start < citation.end <= paragraph.end
            if citation.antecedent_index is not None:
                antecedent = accepted.citations[citation.antecedent_index].citation
                assert antecedent.key == citation.key
                assert antecedent.end <= citation.start

    def test_footnote_id_is_not_linked_to_body_citations(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        accepted = _accepted(make_source(alpha_text))
        footnote_id = accepted.citations[14].citation
        assert footnote_id.kind is K.ID
        assert footnote_id.warnings == ("Id. has no antecedent citation",)

    def test_metadata_flags_survive(self, alpha_text: str, make_source: SourceFactory) -> None:
        accepted = _accepted(make_source(alpha_text))
        last = accepted.citations[-1].citation
        assert last.decision_date == date(2024, 2, 2)
        assert last.warnings == ("CPD year differs from decision year",)
        assert accepted.quality.passed

    def test_citation_crossing_paragraphs_is_flagged(self, make_source: SourceFactory) -> None:
        text = ("The standard is stated in FAR\n\n15.305 and elsewhere. " * 12).strip()
        accepted = _accepted(make_source(text))
        crossing = [o.citation for o in accepted.citations if o.citation.kind is K.FAR]
        assert crossing
        assert all("citation spans a paragraph boundary" in c.warnings for c in crossing)

    def test_normalization_is_deterministic(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        assert normalize_source(make_source(alpha_text)) == normalize_source(
            make_source(alpha_text)
        )


class TestRejectedAndQuarantined:
    @pytest.mark.parametrize(
        "classification",
        [DataClassification.EXPORT_CONTROLLED, DataClassification.CONFIDENTIAL],
    )
    def test_policy_denial_retains_no_content(
        self, alpha_text: str, make_source: SourceFactory, classification: DataClassification
    ) -> None:
        outcome = normalize_source(make_source(alpha_text, classification=classification))
        assert isinstance(outcome, RejectedDocument)
        assert set(RejectedDocument.model_fields) == {"source_system", "source_key", "reason"}
        assert "sustain" not in outcome.model_dump_json()

    def test_invalid_source_key_is_quarantined(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        outcome = normalize_source(make_source(alpha_text, source_key="bad#key"))
        assert isinstance(outcome, QuarantinedDocument)
        assert outcome.reason is QuarantineReason.INVALID_SOURCE
        assert outcome.version is None

    def test_oversized_source_is_quarantined_before_extraction(
        self, make_source: SourceFactory
    ) -> None:
        text = "An oversized but otherwise ordinary paragraph of decision text. " * 80_000
        outcome = normalize_source(make_source(text))
        assert isinstance(outcome, QuarantinedDocument)
        assert outcome.detail == "failed checks: too_long"

    def test_quality_failure_is_quarantined_with_evidence(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        outcome = normalize_source(make_source(alpha_text.replace("DIGEST", "DIG�ST")))
        assert isinstance(outcome, QuarantinedDocument)
        assert outcome.reason is QuarantineReason.QUALITY_FAILED
        assert outcome.detail == "failed checks: replacement_characters"
        assert outcome.version is not None
        assert outcome.quality is not None
