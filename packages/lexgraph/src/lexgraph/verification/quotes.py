"""Deterministic quotation verification against exact source text.

A quotation is checked against an evidence span (normally one paragraph). Outcomes:

* EXACT: the quotation occurs character for character.
* NORMALIZED: it occurs after typographic normalization only (dashes, curly quotes,
  whitespace, ligatures) and/or differs only in trailing punctuation [.,;:].
* EDITED: it occurs with *disclosed* edits only: omissions marked by an ellipsis and
  alterations in square brackets. "[T]he" requires "T" or "t" at that position; any other
  bracketed text stands in for at most ``MAX_ALTERATION_CHARS`` of source text.
* NOT_FOUND: no such match.
* UNVERIFIABLE: too little literal text to verify (e.g. mostly brackets or ellipses).

Case changes outside brackets are not accepted: an undisclosed alteration is a failure.
Every matched, omitted and altered span is reported in ORIGINAL source offsets.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

from lexgraph.common.text import NormalizedText, normalize_for_matching

MAX_ALTERATION_CHARS = 120
MAX_EDITS = 12
MIN_LITERAL_FRACTION = 0.6
MIN_LITERAL_CHARS = 8
_EDIT = re.compile(r"(\.\s?\.\s?\.|\[[^\[\]]{0,200}\])")
_QUOTE_MARKS = "\"' "
_TRAILING_PUNCTUATION = ".,;:"


class QuoteStatus(StrEnum):
    EXACT = "exact"
    NORMALIZED = "normalized"
    EDITED = "edited"
    NOT_FOUND = "not_found"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True, slots=True)
class QuoteMatch:
    status: QuoteStatus
    matched_spans: tuple[tuple[int, int], ...] = ()
    omitted_spans: tuple[tuple[int, int], ...] = ()
    altered_spans: tuple[tuple[int, int], ...] = ()
    detail: str = ""

    @property
    def verified(self) -> bool:
        return self.status in (QuoteStatus.EXACT, QuoteStatus.NORMALIZED, QuoteStatus.EDITED)


def verify_quotation(quote: str, source: str) -> QuoteMatch:
    stripped = quote.strip().strip(_QUOTE_MARKS)
    if not stripped:
        return QuoteMatch(QuoteStatus.UNVERIFIABLE, detail="empty quotation")
    position = source.find(stripped)
    if position >= 0:
        return QuoteMatch(QuoteStatus.EXACT, ((position, position + len(stripped)),))
    norm_source = normalize_for_matching(source)
    norm_quote = normalize_for_matching(stripped).text.strip(_QUOTE_MARKS)
    for candidate in dict.fromkeys((norm_quote, norm_quote.rstrip(_TRAILING_PUNCTUATION))):
        position = norm_source.text.find(candidate) if candidate else -1
        if position >= 0:
            span = norm_source.original_span(position, position + len(candidate))
            return QuoteMatch(QuoteStatus.NORMALIZED, (span,))
    return _match_edited(norm_quote.rstrip(_TRAILING_PUNCTUATION), norm_source)


def _is_ellipsis(part: str) -> bool:
    return part.startswith(".")


def _literal(parts: list[str], index: int) -> str:
    """A literal segment, trimmed only where it meets an ellipsis (brackets keep spacing)."""
    text = parts[index]
    if index > 0 and _is_ellipsis(parts[index - 1]):
        text = text.lstrip()
    if index + 1 < len(parts) and _is_ellipsis(parts[index + 1]):
        text = text.rstrip()
    return text


def _edit_pattern(part: str, index: int, last: int) -> tuple[str, str, int] | None:
    """Regex, span kind and literal-character credit for one edit marker."""
    if _is_ellipsis(part):
        # Leading and trailing ellipses omit nothing that can be checked.
        return ("(.*?)", "omitted", 0) if 0 < index < last else None
    content = part[1:-1]
    if len(content) == 1 and content.isalpha():
        return f"([{re.escape(content.lower())}{re.escape(content.upper())}])", "altered", 1
    return f"(.{{0,{MAX_ALTERATION_CHARS}}}?)", "altered", 0


def _compile(quote: str) -> tuple[re.Pattern[str], list[str]] | QuoteMatch:
    """Build a regex: literal segments are capture groups, edits become constrained gaps."""
    parts = _EDIT.split(quote)
    edit_count = len(parts) // 2
    if edit_count == 0:
        return QuoteMatch(QuoteStatus.NOT_FOUND, detail="no exact or normalized match")
    if edit_count > MAX_EDITS:
        return QuoteMatch(QuoteStatus.UNVERIFIABLE, detail=f"more than {MAX_EDITS} edits")
    pattern: list[str] = []
    kinds: list[str] = []
    literal_chars = 0
    for index, part in enumerate(parts):
        if index % 2 == 0:
            literal = _literal(parts, index)
            if literal:
                pattern.append(f"({re.escape(literal)})")
                kinds.append("literal")
                literal_chars += len(literal.strip())
            continue
        edit = _edit_pattern(part, index, len(parts) - 1)
        if edit is not None:
            pattern.append(edit[0])
            kinds.append(edit[1])
            literal_chars += edit[2]
    visible = len(_EDIT.sub("", quote).strip())
    if literal_chars < max(MIN_LITERAL_CHARS, MIN_LITERAL_FRACTION * visible):
        return QuoteMatch(QuoteStatus.UNVERIFIABLE, detail="too little literal text to verify")
    return re.compile("".join(pattern), re.DOTALL), kinds


def _match_edited(quote: str, source: NormalizedText) -> QuoteMatch:
    compiled = _compile(quote)
    if isinstance(compiled, QuoteMatch):
        return compiled
    regex, kinds = compiled
    match = regex.search(source.text)
    if match is None:
        return QuoteMatch(QuoteStatus.NOT_FOUND, detail="no match with the disclosed edits")
    spans: dict[str, list[tuple[int, int]]] = {"literal": [], "omitted": [], "altered": []}
    for group, kind in enumerate(kinds, start=1):
        start, end = match.span(group)
        if end > start:
            spans[kind].append(source.original_span(start, end))
    return QuoteMatch(
        QuoteStatus.EDITED,
        matched_spans=tuple(spans["literal"]),
        omitted_spans=tuple(spans["omitted"]),
        altered_spans=tuple(spans["altered"]),
    )
