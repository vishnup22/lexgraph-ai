from collections.abc import Callable

import pytest

from lexgraph.common.errors import IntegrityError
from lexgraph.common.hashing import sha256_text
from lexgraph.common.limits import MAX_DOCUMENT_CHARS
from lexgraph.documents.builder import SourceDocument, build_document_version
from lexgraph.documents.model import DocumentVersion, ParagraphKind
from lexgraph.documents.quality import (
    QualityCheck,
    QualityFinding,
    QualityThresholds,
    Severity,
    assess_quality,
)
from lexgraph.documents.segmentation import segment_paragraphs

SourceFactory = Callable[..., SourceDocument]

VERSION_ID = "synthetic:x@" + "0" * 16


def _rebuild(version: DocumentVersion, **changes: object) -> DocumentVersion:
    data = version.model_dump()
    data.update(changes)
    return DocumentVersion.model_validate(data)


def _checks(findings: tuple[QualityFinding, ...]) -> set[QualityCheck]:
    return {finding.check for finding in findings}


class TestSegmentation:
    def test_every_paragraph_is_an_exact_raw_span(self, alpha_version: DocumentVersion) -> None:
        for para in alpha_version.paragraphs:
            assert alpha_version.raw_text[para.start : para.end] == para.text
            assert para.text == para.text.strip()

    def test_kinds_footnotes_and_references(self, alpha_version: DocumentVersion) -> None:
        by_text = {p.text: p for p in alpha_version.paragraphs}
        assert by_text["DIGEST"].kind is ParagraphKind.HEADING
        assert by_text["We sustain the protest."].kind is ParagraphKind.BODY
        footnotes = [p for p in alpha_version.paragraphs if p.kind is ParagraphKind.FOOTNOTE]
        assert [f.footnote_number for f in footnotes] == [1, 2]
        assert all(p.ordinal > footnotes[0].ordinal - 1 for p in footnotes)
        referencing = [p for p in alpha_version.paragraphs if p.footnote_refs]
        assert [p.footnote_refs for p in referencing] == [(1,), (2,)]

    def test_bracketed_letters_are_not_footnote_references(self) -> None:
        paragraphs = segment_paragraphs(VERSION_ID, "The agency ha[s] [T]he right [12].")
        assert paragraphs[0].footnote_refs == (12,)

    def test_leading_bracket_block_followed_by_text_stays_body(self) -> None:
        raw = "[1] Not a footnote because text follows.\n\nOrdinary closing paragraph."
        kinds = [p.kind for p in segment_paragraphs(VERSION_ID, raw)]
        assert kinds == [ParagraphKind.BODY, ParagraphKind.BODY]

    def test_whitespace_only_separators_and_crlf(self) -> None:
        raw = "First paragraph.\r\n \t\r\nSecond paragraph.\n\n\n\n"
        paragraphs = segment_paragraphs(VERSION_ID, raw)
        assert [p.text for p in paragraphs] == ["First paragraph.", "Second paragraph."]
        assert [p.ordinal for p in paragraphs] == [1, 2]

    def test_empty_text_has_no_paragraphs(self) -> None:
        assert segment_paragraphs(VERSION_ID, " \n\n ") == ()


class TestDocumentVersion:
    def test_build_is_deterministic(self, alpha_text: str, make_source: SourceFactory) -> None:
        first = build_document_version(make_source(alpha_text))
        second = build_document_version(make_source(alpha_text))
        assert first == second
        assert first.document_id == "synthetic:b-900001.2"
        assert first.version_id == f"synthetic:b-900001.2@{sha256_text(alpha_text)[:16]}"

    def test_changed_text_produces_a_new_version(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        original = build_document_version(make_source(alpha_text))
        edited = build_document_version(make_source(alpha_text.replace("sustain", "deny")))
        assert edited.document_id == original.document_id
        assert edited.version_id != original.version_id

    def test_tampered_raw_text_is_rejected(self, alpha_version: DocumentVersion) -> None:
        with pytest.raises(IntegrityError, match="raw text hash"):
            _rebuild(alpha_version, raw_text=alpha_version.raw_text + " ")

    def test_mismatched_version_id_is_rejected(self, alpha_version: DocumentVersion) -> None:
        with pytest.raises(IntegrityError, match="version id"):
            _rebuild(alpha_version, version_id="synthetic:b-900001.2@" + "f" * 16)

    def test_paragraph_text_must_equal_raw_span(self, alpha_version: DocumentVersion) -> None:
        paragraphs = list(alpha_version.model_dump()["paragraphs"])
        target = next(i for i, p in enumerate(paragraphs) if p["text"] == "Decision")
        paragraphs[target]["text"] = "Decisi0n"
        paragraphs[target]["text_sha256"] = sha256_text("Decisi0n")
        with pytest.raises(IntegrityError, match="differs from raw source"):
            _rebuild(alpha_version, paragraphs=paragraphs)

    def test_paragraph_hash_is_checked(self, alpha_version: DocumentVersion) -> None:
        paragraphs = list(alpha_version.model_dump()["paragraphs"])
        paragraphs[0]["text_sha256"] = "0" * 64
        with pytest.raises(IntegrityError, match="paragraph hash"):
            _rebuild(alpha_version, paragraphs=paragraphs)

    def test_ordinals_must_be_sequential(self, alpha_version: DocumentVersion) -> None:
        paragraphs = list(alpha_version.model_dump()["paragraphs"])
        paragraphs[0], paragraphs[1] = paragraphs[1], paragraphs[0]
        with pytest.raises(IntegrityError, match="ordinal"):
            _rebuild(alpha_version, paragraphs=paragraphs)

    def test_paragraph_id_must_match_version(self, alpha_version: DocumentVersion) -> None:
        paragraphs = list(alpha_version.model_dump()["paragraphs"])
        paragraphs[0]["paragraph_id"] = paragraphs[0]["paragraph_id"].replace("#p1", "#p9")
        with pytest.raises(IntegrityError, match="id does not match"):
            _rebuild(alpha_version, paragraphs=paragraphs)

    def test_overlapping_spans_are_rejected(self, alpha_version: DocumentVersion) -> None:
        paragraphs = list(alpha_version.model_dump()["paragraphs"])
        paragraphs[1]["start"] = paragraphs[0]["start"]
        with pytest.raises(IntegrityError, match="overlapping"):
            _rebuild(alpha_version, paragraphs=paragraphs)

    def test_paragraph_lookup(self, alpha_version: DocumentVersion) -> None:
        first, second = alpha_version.paragraphs[0], alpha_version.paragraphs[1]
        assert alpha_version.paragraph(1) == first
        assert alpha_version.paragraph_at_offset(first.start) == first
        assert alpha_version.paragraph_at_offset(first.end - 1) == first
        assert alpha_version.paragraph_at_offset(first.end) is None  # separator whitespace
        assert alpha_version.paragraph_at_offset(second.start) == second
        assert alpha_version.paragraph_at_offset(len(alpha_version.raw_text) + 10) is None
        with pytest.raises(KeyError):
            alpha_version.paragraph(0)
        with pytest.raises(KeyError):
            alpha_version.paragraph(len(alpha_version.paragraphs) + 1)


class TestQuality:
    def test_fixture_passes_without_findings(self, alpha_version: DocumentVersion) -> None:
        report = assess_quality(alpha_version)
        assert report.passed
        assert report.findings == ()

    def test_short_text_and_missing_body_fail(self, make_source: SourceFactory) -> None:
        version = build_document_version(make_source("Heading Only"))
        report = assess_quality(version)
        assert not report.passed
        assert _checks(report.findings) == {QualityCheck.TOO_SHORT, QualityCheck.NO_BODY}

    def test_max_threshold_cannot_exceed_processing_limit(self) -> None:
        with pytest.raises(ValueError, match="less than or equal"):
            QualityThresholds(max_text_chars=MAX_DOCUMENT_CHARS + 1)

    def test_threshold_is_configurable(self, make_source: SourceFactory) -> None:
        version = build_document_version(make_source("A short but complete sentence."))
        assert assess_quality(version, QualityThresholds(min_text_chars=10)).passed

    @pytest.mark.parametrize(
        ("damage", "check"),
        [
            ("�", QualityCheck.REPLACEMENT_CHARACTERS),
            ("\x07", QualityCheck.CONTROL_CHARACTERS),
        ],
    )
    def test_encoding_damage_fails(
        self, alpha_text: str, make_source: SourceFactory, damage: str, check: QualityCheck
    ) -> None:
        version = build_document_version(make_source(alpha_text.replace("Background", damage)))
        report = assess_quality(version)
        assert not report.passed
        assert check in _checks(report.findings)

    def test_footnote_consistency_warnings(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        text = alpha_text.replace("Department of Examples.[1]", "Department of Examples.[7]")
        report = assess_quality(build_document_version(make_source(text)))
        assert report.passed  # warnings do not quarantine
        details = {(f.check, f.severity, f.detail) for f in report.findings}
        assert details == {
            (
                QualityCheck.DANGLING_FOOTNOTE_REFERENCE,
                Severity.WARNING,
                "reference [7] has no footnote text",
            ),
            (
                QualityCheck.UNREFERENCED_FOOTNOTE,
                Severity.WARNING,
                "footnote [1] is never referenced",
            ),
        }

    def test_duplicate_footnote_numbers_fail(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        text = alpha_text.replace("[2] Id.", "[1] Id.")
        report = assess_quality(build_document_version(make_source(text)))
        assert not report.passed
        assert QualityCheck.DUPLICATE_FOOTNOTE_NUMBER in _checks(report.findings)
