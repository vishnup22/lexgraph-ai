"""Deterministic paragraph segmentation for plain-text legal decisions.

Paragraphs are maximal runs of text separated by one or more blank lines. Offsets point
into the original text; leading/trailing whitespace of each block is excluded from the
span but nothing inside the span is altered.

Classification rules (deliberately conservative; ambiguous blocks are BODY):
  * FOOTNOTE: one of the trailing run of blocks that each start with ``[n] ``. A block
    starting with ``[n]`` that is followed by ordinary text stays BODY.
  * HEADING: a single short line without terminal punctuation (this includes caption
    lines such as ``File: B-900001``).
Footnote references in body text are ``[n]`` with digits only; bracketed letters such as
``ha[s]`` are quotation alterations, not references.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from lexgraph.common.hashing import sha256_text
from lexgraph.common.ids import make_paragraph_id
from lexgraph.documents.model import Paragraph, ParagraphKind

_BLOCK_SPLIT = re.compile(r"\n[ \t\r\f\v]*\n")
_FOOTNOTE_START = re.compile(r"^\[(\d{1,3})\]\s")
_FOOTNOTE_REF = re.compile(r"\[(\d{1,3})\]")
_MAX_HEADING_CHARS = 80


@dataclass(frozen=True, slots=True)
class _Block:
    start: int
    end: int
    text: str


def _blocks(raw_text: str) -> Iterator[_Block]:
    cursor = 0
    for separator in [*_BLOCK_SPLIT.finditer(raw_text), None]:
        stop = separator.start() if separator else len(raw_text)
        chunk = raw_text[cursor:stop]
        stripped_left = len(chunk) - len(chunk.lstrip())
        stripped = chunk.strip()
        if stripped:
            start = cursor + stripped_left
            yield _Block(start=start, end=start + len(stripped), text=stripped)
        if separator:
            cursor = separator.end()


def _is_heading(text: str) -> bool:
    return (
        "\n" not in text
        and len(text) <= _MAX_HEADING_CHARS
        and not _FOOTNOTE_START.match(text)
        and text[-1] not in ".:;,?!\"'”’)"
    )


def segment_paragraphs(version_id: str, raw_text: str) -> tuple[Paragraph, ...]:
    blocks = list(_blocks(raw_text))
    # Footnotes are the trailing run of blocks that each start with "[n] ".
    first_footnote = len(blocks)
    for index in range(len(blocks) - 1, -1, -1):
        if _FOOTNOTE_START.match(blocks[index].text):
            first_footnote = index
        else:
            break

    paragraphs: list[Paragraph] = []
    for index, block in enumerate(blocks):
        ordinal = index + 1
        footnote_number: int | None = None
        if index >= first_footnote:
            kind = ParagraphKind.FOOTNOTE
            start_match = _FOOTNOTE_START.match(block.text)
            footnote_number = int(start_match.group(1)) if start_match else None
            refs_text = block.text[start_match.end() :] if start_match else block.text
        elif _is_heading(block.text):
            kind = ParagraphKind.HEADING
            refs_text = block.text
        else:
            kind = ParagraphKind.BODY
            refs_text = block.text
        refs = tuple(int(m.group(1)) for m in _FOOTNOTE_REF.finditer(refs_text))
        paragraphs.append(
            Paragraph(
                paragraph_id=make_paragraph_id(version_id, ordinal),
                ordinal=ordinal,
                kind=kind,
                start=block.start,
                end=block.end,
                text=block.text,
                text_sha256=sha256_text(block.text),
                footnote_number=footnote_number,
                footnote_refs=refs,
            )
        )
    return tuple(paragraphs)
