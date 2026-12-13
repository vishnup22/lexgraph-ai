"""Summary acceptance rules and deterministic comparison (LEX-009). Pure functions."""

from collections.abc import Callable

import pytest

from lexgraph.agents.summary import (
    DraftDocumentSummary,
    DraftParagraphSummaries,
    _accept,
    _cited,
    quotations_hold,
)
from lexgraph.documents import compare
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.compare import MAX_DIFF_CHARS, Change, compare_versions, word_diff
from lexgraph.documents.model import DocumentVersion
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source

LONG = "The agency must document its evaluation in the contemporaneous record. " * 4


def _version(make_source: Callable[..., SourceDocument], *paragraphs: str) -> DocumentVersion:
    outcome = normalize_source(make_source("\n\n".join(paragraphs)))
    assert isinstance(outcome, AcceptedDocument)
    return outcome.version


def test_quotations_must_appear_verbatim_in_the_cited_text() -> None:
    source = "The protester argued that the “agency erred” in its evaluation."
    assert quotations_hold('It argued the "agency erred".', [source])
    assert quotations_hold("No quotation at all.", [source])
    assert not quotations_hold('It said "the agency never errs".', [source])


def test_accept_keeps_one_valid_summary_per_paragraph(
    make_source: Callable[..., SourceDocument],
) -> None:
    version = _version(make_source, LONG, LONG.replace("agency", "Army"))
    first, second = version.paragraphs[0], version.paragraphs[1]
    draft = DraftParagraphSummaries.model_validate(
        {
            "summaries": [
                {"paragraph_id": first.paragraph_id, "one_sentence": "A.", "short": "A."},
                {"paragraph_id": first.paragraph_id, "one_sentence": "B.", "short": "B."},
                {"paragraph_id": "elsewhere", "one_sentence": "C.", "short": "C."},
                {
                    "paragraph_id": second.paragraph_id,
                    "one_sentence": 'Said "x y z".',
                    "short": "D.",
                },
            ]
        }
    )
    accepted = _accept([first, second], draft)
    # Two summaries for one paragraph: both rejected, whichever came first.
    assert accepted.summaries == []
    assert accepted.rejected == [
        first.paragraph_id,
        first.paragraph_id,
        "elsewhere",
        second.paragraph_id,
    ]
    assert [m.paragraph_id for m in accepted.missing] == [first.paragraph_id, second.paragraph_id]


def test_document_items_need_valid_citations() -> None:
    texts = {"p1": "The tribunal sustained the protest.", "p2": "Other text."}
    empty: list[object] = []
    draft = DraftDocumentSummary.model_validate(
        {
            "executive_summary": [{"text": "Sustained.", "paragraph_ids": ["p1", "p1"]}],
            "key_facts": [{"text": "Mixed.", "paragraph_ids": ["p1", "p3"]}],
            "issues": empty,
            "arguments": empty,
            "holdings": [{"text": '"sustained the protest"', "paragraph_ids": ["p2", "p1"]}],
            "outcome": [{"text": '"denied"', "paragraph_ids": ["p1"]}],
        }
    )
    sections, rejected = _cited(draft, texts, {"p1", "p2"})
    assert sections["executive_summary"][0].paragraph_ids == ["p1"]
    assert sections["key_facts"] == []
    assert sections["outcome"] == []
    assert len(sections["holdings"]) == 1  # the quotation is in one of the cited paragraphs
    assert rejected == 2


def test_comparison_aligns_same_changed_added_removed_and_moved(
    make_source: Callable[..., SourceDocument],
) -> None:
    a1 = "First paragraph about the solicitation and its evaluation factors in detail."
    a2 = "The agency assigned a weakness to the proposal for staffing reasons alone."
    a3 = "This paragraph will be deleted entirely from the later version of the text."
    a4 = "A closing paragraph that is moved to the beginning of the revised decision."
    b2 = "The agency assigned a significant weakness to the proposal for staffing reasons."
    b5 = "An entirely new paragraph about corrective action and its scope and timing."
    left = _version(make_source, a1, a2, a3, a4, LONG)  # LONG: the corpus length minimum
    right = _version(make_source, a4, a1, b2, b5, LONG)
    result = compare_versions(left, right)
    changes = [p.change for p in result.paragraphs]
    assert result.same_document
    assert result.counts == {"same": 2, "changed": 1, "added": 1, "removed": 1, "moved": 1}
    assert Change.MOVED in changes
    changed = next(p for p in result.paragraphs if p.change is Change.CHANGED)
    assert changed.similarity is not None
    assert changed.similarity >= 0.5
    ops = [(s.op, s.text) for s in changed.segments]
    assert ("insert", " significant") in ops
    assert "".join(s.text for s in changed.segments if s.op != "insert") == a2
    assert "".join(s.text for s in changed.segments if s.op != "delete") == b2


def test_identical_versions_compare_as_same(make_source: Callable[..., SourceDocument]) -> None:
    version = _version(make_source, LONG, LONG.replace("agency", "Army"))
    result = compare_versions(version, version)
    assert {p.change for p in result.paragraphs} == {Change.SAME}


def test_word_diff_is_lossless_and_long_paragraphs_are_not_diffed(
    make_source: Callable[..., SourceDocument],
) -> None:
    assert [(s.op, s.text) for s in word_diff("a b c", "a x c")] == [
        ("equal", "a "),
        ("delete", "b"),
        ("insert", "x"),
        ("equal", " c"),
    ]
    huge = "word " * (MAX_DIFF_CHARS // 4)
    left = _version(make_source, huge + "end.")
    right = _version(make_source, huge + "finish.")
    changed = compare_versions(left, right).paragraphs[0]
    assert changed.change is Change.CHANGED
    assert changed.diff_omitted
    assert changed.segments == []


def test_comparison_limits_are_refused_or_reported_never_truncated(
    make_source: Callable[..., SourceDocument], monkeypatch: pytest.MonkeyPatch
) -> None:
    left = _version(make_source, LONG, LONG.replace("agency", "Army"))
    right = _version(make_source, LONG.replace("agency", "Navy"), LONG.replace("agency", "Air"))
    monkeypatch.setattr(compare, "MAX_PAIRING", 1)  # a 2 x 2 region is too large to pair
    paired = compare_versions(left, right)
    assert paired.counts["removed"] == 2
    assert paired.counts["added"] == 2
    monkeypatch.setattr(compare, "MAX_PARAGRAPHS", 1)
    with pytest.raises(ValueError, match="limited to 1 paragraphs"):
        compare_versions(left, right)


def test_unrelated_paragraphs_of_similar_length_are_not_paired(
    make_source: Callable[..., SourceDocument],
) -> None:
    """Review regression: whitespace no longer inflates similarity."""
    left = _version(make_source, LONG, "The agency rejected the proposal as late. " * 12)
    right = _version(make_source, LONG, "The protester filed the appeal on time. " * 12)
    result = compare_versions(left, right)
    assert [p.change for p in result.paragraphs] == [Change.SAME, Change.REMOVED, Change.ADDED]


def test_a_moved_paragraph_is_matched_before_similar_ones_are_paired(
    make_source: Callable[..., SourceDocument],
) -> None:
    moved = LONG.replace("agency", "Army")
    left = _version(make_source, LONG, moved, LONG.replace("agency", "Navy"))
    right = _version(
        make_source, LONG.replace("agency", "Navy"), LONG, moved.replace("Army", "Army.")
    )
    changes = {p.change for p in compare_versions(left, right).paragraphs}
    assert Change.MOVED in changes
