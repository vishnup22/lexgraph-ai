import pytest

from lexgraph.common.errors import IntegrityError, InvalidIdentifierError, UnknownEvidenceError
from lexgraph.documents.model import DataClassification, DocumentVersion, ParagraphKind
from lexgraph.evidence.registry import EvidenceRegistry


@pytest.fixture
def registry(alpha_version: DocumentVersion) -> EvidenceRegistry:
    store = EvidenceRegistry()
    store.add(alpha_version)
    return store


def _body_paragraph(version: DocumentVersion) -> str:
    return next(p for p in version.paragraphs if p.text.startswith("We sustain")).paragraph_id


class TestResolve:
    def test_paragraph_resolves_to_exact_source_text(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        paragraph_id = _body_paragraph(alpha_version)
        span = registry.resolve(paragraph_id)
        assert span.text == "We sustain the protest."
        assert alpha_version.raw_text[span.raw_start : span.raw_end] == span.text
        assert span.paragraph_kind is ParagraphKind.BODY
        assert span.document_id == alpha_version.document_id

    def test_character_span_resolves(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        span = registry.resolve(f"{_body_paragraph(alpha_version)}:3-10")
        assert span.text == "sustain"
        assert alpha_version.raw_text[span.raw_start : span.raw_end] == "sustain"

    def test_unknown_version(self, registry: EvidenceRegistry) -> None:
        with pytest.raises(UnknownEvidenceError, match="unknown document version"):
            registry.resolve("synthetic:b-900001.2@" + "a" * 16 + "#p1")

    def test_paragraph_out_of_range(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        with pytest.raises(UnknownEvidenceError, match="paragraph does not exist"):
            registry.resolve(f"{alpha_version.version_id}#p999")

    def test_span_beyond_paragraph(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        with pytest.raises(UnknownEvidenceError, match="exceeds paragraph length"):
            registry.resolve(f"{_body_paragraph(alpha_version)}:0-24")

    def test_malformed(self, registry: EvidenceRegistry) -> None:
        with pytest.raises(InvalidIdentifierError):
            registry.resolve("evidence-1")

    def test_add_is_idempotent(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        registry.add(alpha_version)
        assert registry.resolve(_body_paragraph(alpha_version)).text == "We sustain the protest."


def test_conflicting_record_for_same_version_is_refused(
    registry: EvidenceRegistry, alpha_version: DocumentVersion
) -> None:
    # Same raw text (so same version id) but a different classification: must not be
    # silently ignored or overwritten. Regression test for review finding 1.
    altered = alpha_version.model_copy(update={"classification": DataClassification.INTERNAL})
    with pytest.raises(IntegrityError, match="conflicting record"):
        registry.add(altered)
    assert registry.resolve(_body_paragraph(alpha_version)).text == "We sustain the protest."


class TestCheckReferences:
    def test_scope_rules(self, registry: EvidenceRegistry, alpha_version: DocumentVersion) -> None:
        paragraph = _body_paragraph(alpha_version)
        other = alpha_version.paragraphs[0].paragraph_id
        span_in_scope = f"{paragraph}:3-10"
        result = registry.check_references(
            [paragraph, span_in_scope, other, "fabricated-id", f"{other}:0-5"],
            supplied_scope=frozenset({paragraph, f"{other}:0-5"}),
        )
        assert [s.evidence_id for s in result.accepted] == [
            paragraph,
            span_in_scope,
            f"{other}:0-5",
        ]
        assert [(r.evidence_id, r.reason) for r in result.rejected] == [
            (other, "not in supplied evidence scope"),
            ("fabricated-id", "malformed evidence id 'fabricated-id'"),
        ]
        assert not result.all_valid

    def test_existing_but_unsupplied_evidence_is_rejected(
        self, registry: EvidenceRegistry, alpha_version: DocumentVersion
    ) -> None:
        result = registry.check_references([_body_paragraph(alpha_version)], frozenset())
        assert result.accepted == ()
        assert len(result.rejected) == 1

    def test_unknown_ids_are_rejected_with_reason(self, registry: EvidenceRegistry) -> None:
        missing = "synthetic:b-900001.2@" + "b" * 16 + "#p1"
        result = registry.check_references([missing], frozenset({missing}))
        assert result.rejected[0].reason.startswith("unknown document version")

    def test_empty_reference_list_is_valid(self, registry: EvidenceRegistry) -> None:
        assert registry.check_references([], frozenset()).all_valid
