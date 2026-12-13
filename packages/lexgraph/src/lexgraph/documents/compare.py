"""Deterministic comparison of two document versions (LEX-009). No model is involved.

Paragraphs are aligned by the hash of their text (``difflib`` over the hash sequences), so
identical paragraphs always match. A paragraph whose identical text appears out of order is
reported as moved before anything else is paired. Within a differing region, the remaining
paragraphs are paired in order when their words are similar enough (whitespace is not
scored), and a paired paragraph gets a lossless word-level diff. Nothing is
truncated: inputs over the limits are refused, and a diff too long to compute is reported
as omitted rather than shortened.
"""

import re
from collections.abc import Sequence
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from lexgraph.documents.model import DocumentVersion, Paragraph

MAX_PARAGRAPHS = 3000  # per version
MAX_PAIRING = 10_000  # paragraph pairs scored within one differing region
MAX_DIFF_CHARS = 20_000  # per paragraph, for the word-level diff
MIN_SIMILARITY = 0.5
MAX_SCORED_WORDS = 2000  # words per paragraph used for the similarity score (not the diff)
_TOKEN = re.compile(r"\S+|\s+")


class Change(StrEnum):
    SAME = "same"
    CHANGED = "changed"
    ADDED = "added"
    REMOVED = "removed"
    MOVED = "moved"


class Segment(BaseModel):
    op: Literal["equal", "insert", "delete"]
    text: str


class AlignedParagraph(BaseModel):
    change: Change
    left_id: str | None
    right_id: str | None
    left_ordinal: int | None
    right_ordinal: int | None
    similarity: float | None = None  # word-level, for changed paragraphs
    segments: list[Segment] = []  # word-level diff, for changed paragraphs
    diff_omitted: bool = False  # too long to diff; compare the original texts


class Comparison(BaseModel):
    left_version_id: str
    right_version_id: str
    same_document: bool
    counts: dict[str, int]
    paragraphs: list[AlignedParagraph]


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text)


def _similarity(left: Paragraph, right: Paragraph) -> float:
    """Word similarity; whitespace runs are not scored (they match between any texts)."""
    words = (left.text.split()[:MAX_SCORED_WORDS], right.text.split()[:MAX_SCORED_WORDS])
    matcher = SequenceMatcher(None, words[0], words[1], autojunk=False)
    upper = matcher.quick_ratio()  # cheap upper bound: skip the exact ratio when it cannot pass
    return upper if upper < MIN_SIMILARITY else matcher.ratio()


def word_diff(left: str, right: str) -> list[Segment]:
    """Word-level diff of two texts; equal and changed runs alternate, in order."""
    a, b = _tokens(left), _tokens(right)
    segments: list[Segment] = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            segments.append(Segment(op="equal", text="".join(a[i1:i2])))
            continue
        if i2 > i1:
            segments.append(Segment(op="delete", text="".join(a[i1:i2])))
        if j2 > j1:
            segments.append(Segment(op="insert", text="".join(b[j1:j2])))
    return segments


def _changed(left: Paragraph, right: Paragraph, similarity: float) -> AlignedParagraph:
    too_long = max(len(left.text), len(right.text)) > MAX_DIFF_CHARS
    return AlignedParagraph(
        change=Change.CHANGED,
        left_id=left.paragraph_id,
        right_id=right.paragraph_id,
        left_ordinal=left.ordinal,
        right_ordinal=right.ordinal,
        similarity=round(similarity, 3),
        segments=[] if too_long else word_diff(left.text, right.text),
        diff_omitted=too_long,
    )


def _one_side(paragraph: Paragraph, change: Change) -> AlignedParagraph:
    left = change is Change.REMOVED
    return AlignedParagraph(
        change=change,
        left_id=paragraph.paragraph_id if left else None,
        right_id=None if left else paragraph.paragraph_id,
        left_ordinal=paragraph.ordinal if left else None,
        right_ordinal=None if left else paragraph.ordinal,
    )


def _pair_region(lefts: Sequence[Paragraph], rights: Sequence[Paragraph]) -> list[AlignedParagraph]:
    """Pair paragraphs of a differing region in order, by similarity; the rest are removed
    or added. Regions too large to score are reported as removed and added."""
    if len(lefts) * len(rights) > MAX_PAIRING:
        return [_one_side(p, Change.REMOVED) for p in lefts] + [
            _one_side(p, Change.ADDED) for p in rights
        ]
    out: list[AlignedParagraph] = []
    next_right = 0
    for left in lefts:
        scored = [(_similarity(left, r), j) for j, r in enumerate(rights) if j >= next_right]
        best = max(scored, key=lambda t: (t[0], -t[1]), default=(0.0, -1))  # earliest wins
        if best[0] < MIN_SIMILARITY:
            out.append(_one_side(left, Change.REMOVED))
            continue
        out += [_one_side(r, Change.ADDED) for r in rights[next_right : best[1]]]
        out.append(_changed(left, rights[best[1]], best[0]))
        next_right = best[1] + 1
    return out + [_one_side(r, Change.ADDED) for r in rights[next_right:]]


def _moves(lefts: Sequence[Paragraph], rights: Sequence[Paragraph]) -> dict[str, AlignedParagraph]:
    """Unaligned paragraphs whose identical text is unaligned on the other side: moved.
    Matched first, so a moved paragraph is never paired with some other paragraph."""
    available: dict[str, list[Paragraph]] = {}
    for right in rights:
        available.setdefault(right.text_sha256, []).append(right)
    moved: dict[str, AlignedParagraph] = {}
    for left in lefts:
        candidates = available.get(left.text_sha256)
        if not candidates:
            continue
        right = candidates.pop(0)
        moved[left.paragraph_id] = AlignedParagraph(
            change=Change.MOVED,
            left_id=left.paragraph_id,
            right_id=right.paragraph_id,
            left_ordinal=left.ordinal,
            right_ordinal=right.ordinal,
        )
    return moved


def compare_versions(left: DocumentVersion, right: DocumentVersion) -> Comparison:
    if max(len(left.paragraphs), len(right.paragraphs)) > MAX_PARAGRAPHS:
        raise ValueError(f"comparison is limited to {MAX_PARAGRAPHS} paragraphs per version")
    a, b = left.paragraphs, right.paragraphs
    matcher = SequenceMatcher(
        None, [p.text_sha256 for p in a], [p.text_sha256 for p in b], autojunk=False
    )
    opcodes = matcher.get_opcodes()
    moved = _moves(
        [x for op, i1, i2, _, _ in opcodes if op != "equal" for x in a[i1:i2]],
        [y for op, _, _, j1, j2 in opcodes if op != "equal" for y in b[j1:j2]],
    )
    paired = {m.left_id for m in moved.values()} | {m.right_id for m in moved.values()}
    aligned: list[AlignedParagraph] = []
    for op, i1, i2, j1, j2 in opcodes:
        if op == "equal":
            aligned += [
                AlignedParagraph(
                    change=Change.SAME,
                    left_id=x.paragraph_id,
                    right_id=y.paragraph_id,
                    left_ordinal=x.ordinal,
                    right_ordinal=y.ordinal,
                )
                for x, y in zip(a[i1:i2], b[j1:j2], strict=True)
            ]
        else:
            aligned += [moved[x.paragraph_id] for x in a[i1:i2] if x.paragraph_id in moved]
            aligned += _pair_region(
                [x for x in a[i1:i2] if x.paragraph_id not in paired],
                [y for y in b[j1:j2] if y.paragraph_id not in paired],
            )
    counts = {change.value: 0 for change in Change}
    for item in aligned:
        counts[item.change.value] += 1
    return Comparison(
        left_version_id=left.version_id,
        right_version_id=right.version_id,
        same_document=left.document_id == right.document_id,
        counts=counts,
        paragraphs=aligned,
    )
