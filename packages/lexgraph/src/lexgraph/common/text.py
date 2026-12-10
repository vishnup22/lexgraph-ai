"""Match-form text normalization with an offset map back to the original.

Original source text is never modified. When text must be compared (citation extraction,
quotation verification, lexical search) we derive a *match form* and keep, for every
character of the match form, the index of the original character it came from. Any match
found in the match form can therefore be reported as an exact span of the original.

Normalizations applied (all typographic, none semantic):
  * Unicode NFKC per character (ligatures, full-width forms, "…" -> "...").
  * Hyphen and dash variants -> "-".
  * Curly single and double quotes -> straight quotes.
  * Soft hyphens and zero-width characters removed.
  * Any run of whitespace (including NBSP and newlines) -> a single space.
Case is preserved; callers decide whether to compare case-insensitively.
"""

import unicodedata
from dataclasses import dataclass

_DASHES = frozenset("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d")
_SINGLE_QUOTES = frozenset("\u2018\u2019\u201a\u201b\u2032")
_DOUBLE_QUOTES = frozenset("\u201c\u201d\u201e\u201f\u2033")
_REMOVED = frozenset("\u00ad\u200b\u200c\u200d\u2060\ufeff")


@dataclass(frozen=True, slots=True)
class NormalizedText:
    """Match-form text plus a map from each match-form index to an original index."""

    text: str
    offsets: tuple[int, ...]
    original_length: int

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        """Map a half-open span of the match form to a half-open span of the original."""
        if not 0 <= start <= end <= len(self.text):
            raise ValueError(f"span {start}:{end} outside normalized text of {len(self.text)}")
        if start == end:
            origin = self.offsets[start] if start < len(self.offsets) else self.original_length
            return origin, origin
        return self.offsets[start], self.offsets[end - 1] + 1


def _map_char(char: str) -> str:
    if char in _REMOVED:
        return ""
    if char in _DASHES:
        return "-"
    if char in _SINGLE_QUOTES:
        return "'"
    if char in _DOUBLE_QUOTES:
        return '"'
    if char.isspace():
        return " "
    return unicodedata.normalize("NFKC", char)


def normalize_for_matching(original: str) -> NormalizedText:
    chars: list[str] = []
    offsets: list[int] = []
    for index, char in enumerate(original):
        for piece in _map_char(char):
            emitted = " " if piece.isspace() else piece
            if emitted == " " and (not chars or chars[-1] == " "):
                continue  # drop leading whitespace and collapse runs to a single space
            chars.append(emitted)
            offsets.append(index)
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return NormalizedText(
        text="".join(chars), offsets=tuple(offsets), original_length=len(original)
    )
