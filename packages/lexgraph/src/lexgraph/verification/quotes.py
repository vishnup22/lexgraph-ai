"""Deterministic quotation verification against exact source text.

A quotation is checked against an evidence span (normally one paragraph). Outcomes:

* EXACT: the quotation occurs character for character.
* NORMALIZED: it occurs after typographic normalization only (dashes, curly quotes,
  whitespace, ligatures) and/or differs only in trailing punctuation [.,;:].
* EDITED: it occurs with *mechanical* disclosed edits only: ``[sic]``, brackets that
  change only letter case ("[T]he", "[The agency]" for "the agency"), and leading or
  trailing ellipses.
* ALTERED: an ellipsis inside the quotation omits source text, or the quotation is located
  only by treating bracketed text as a substitution or insertion of different words.
  Software cannot prove that an omission or substitution preserves meaning (no word list
  can), so the quotation is NOT verified: it is reported, with the omitted text, for
  attorney review.
* TRUNCATED: the quotation matches, but the rest of its source sentence, which it leaves
  out, contains a possible qualification: a negation, condition, exception or limit
  ("unless", "except", "only", ...), a number, amount, percentage or date. Not verified;
  reported for attorney review. Finding no such qualification never proves the context is
  immaterial; it only means nothing was flagged.
* NOT_FOUND: no such match.
* UNVERIFIABLE: too little literal text to verify (e.g. mostly brackets or ellipses).

Case changes outside brackets are not accepted: an undisclosed alteration is a failure.
Every matched, omitted and altered span is reported in ORIGINAL source offsets. Sentence
context is read from the whole paragraph when the caller supplies it, so citing a narrow
character span cannot hide the rest of the sentence.
"""

import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import NamedTuple

from lexgraph.common.text import NormalizedText, normalize_for_matching

MAX_ALTERATION_CHARS = 120
MAX_EDITS = 12
MIN_LITERAL_FRACTION = 0.6
MIN_LITERAL_CHARS = 8
_EDIT = re.compile(r"(\.\s?\.\s?\.|\[[^\[\]]{0,200}\])")
_SIC = re.compile(r"\s?\[sic\]", re.IGNORECASE)
# Possible qualifications in left-out sentence context: negations, conditions, exceptions,
# limits, rejection or attribution to a party ("argues", "we disagree"), numbers, amounts
# and dates. A hit flags the quotation; a miss proves nothing.
_QUALIFIER = re.compile(
    r"\b(?:not|no|never|nor|neither|none|nothing|without|unless|except|cannot|only|solely"
    r"|absent|notwithstanding|but|however|although|though|if|provided|subject\s+to|until"
    r"|disagrees?|rejects?|rejected|false|incorrect|argues?|argued|contends?|contended"
    r"|asserts?|asserted|alleges?|alleged|claims?|claimed|in\s+part"
    r"|other\s+than|to\s+the\s+extent|so\s+long\s+as|one|two|three|four|five|six|seven"
    r"|eight|nine|ten|twenty|thirty|hundred|thousand|million|billion|percent|january"
    r"|february|march|april|june|july|august|september|october|november|december)\b"
    r"|n't\b|[\d$%\u00a7]",
    re.IGNORECASE,
)
# A new sentence starts after ., ? or ! (and closing quotes/brackets) before a capital.
_SENTENCE_BREAK = re.compile(r"[.?!][\"'\u201d\u2019)\]]*\s+(?=[\"'\u201c\u2018(\[]*[A-Z])")
# ... unless the period ends an abbreviation or an initial ("v.", "Acme Corp.", "U.S."). If it
# also ends a sentence, two sentences are read as one: that can only flag more, never less.
_ABBREVIATION = re.compile(
    r"\b(?:[a-z]|vs|inc|corp|co|cos|ltd|llc|llp|bros|assoc|ass'n|int'l|nat'l|gov't|dep't|dept"
    r"|no|nos|sec|art|para|pt|cl|ct|cir|dist|fed|reg|supp|comp|gen|rev|stat|mr|mrs|ms|dr|jr|sr"
    r"|st|cf|e\.g|i\.e)\.$",
    re.IGNORECASE,
)
_MAX_ABBREVIATION = 12
_CONTEXT_CHARS = 160
_QUOTE_MARKS = "\"' "
_INSIGNIFICANT = " \t\n.,;:!?\"'\u201c\u201d\u2018\u2019()[]-\u2013\u2014"
_TRAILING_PUNCTUATION = ".,;:"


class QuoteStatus(StrEnum):
    EXACT = "exact"
    NORMALIZED = "normalized"
    EDITED = "edited"
    ALTERED = "altered"
    TRUNCATED = "truncated"
    NOT_FOUND = "not_found"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True, slots=True)
class QuoteMatch:
    status: QuoteStatus
    matched_spans: tuple[tuple[int, int], ...] = ()
    omitted_spans: tuple[tuple[int, int], ...] = ()
    altered_spans: tuple[tuple[int, int], ...] = ()
    detail: str = ""
    context: tuple[str, str] = ("", "")  # source sentence text before / after the quotation

    @property
    def verified(self) -> bool:
        return self.status in (QuoteStatus.EXACT, QuoteStatus.NORMALIZED, QuoteStatus.EDITED)

    @property
    def whole_sentence(self) -> bool:
        """Verified, and leaves out nothing of its source sentence(s) but punctuation."""
        return self.verified and not any(part.strip(_INSIGNIFICANT) for part in self.context)


# Statuses that locate the quotation but need an attorney to judge the edit or omission.
NEEDS_REVIEW = frozenset({QuoteStatus.ALTERED, QuoteStatus.TRUNCATED})


def verify_quotation(
    quote: str, source: str, *, paragraph: str | None = None, offset: int = 0
) -> QuoteMatch:
    """Verify ``quote`` against ``source``. ``paragraph`` is the full paragraph containing
    ``source`` at ``offset``; sentence context is read from it (default: ``source``)."""
    match = _locate(quote, source)
    if not match.verified:
        return match
    return _in_context(match, source if paragraph is None else paragraph, offset)


def _locate(quote: str, source: str) -> QuoteMatch:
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


class _Pattern(NamedTuple):
    regex: re.Pattern[str]
    kinds: list[str]  # "literal" | "omitted" | "altered", one per capture group
    literal_chars: int


def _is_ellipsis(part: str) -> bool:
    return part.startswith(".")


def _is_substitution(part: str) -> bool:
    """A bracket that may stand for different source words (anything but one letter)."""
    content = part[1:-1]
    return part.startswith("[") and not (len(content) == 1 and content.isalpha())


def _literal(parts: list[str], index: int) -> str:
    """A literal segment, trimmed only where it meets an ellipsis (brackets keep spacing)."""
    text = parts[index]
    if index > 0 and _is_ellipsis(parts[index - 1]):
        text = text.lstrip()
    if index + 1 < len(parts) and _is_ellipsis(parts[index + 1]):
        text = text.rstrip()
    return text


def _edit_pattern(part: str, interior: bool, *, substantive: bool) -> tuple[str, str, int] | None:
    """Regex, span kind and literal-character credit for one edit marker.

    Mechanical mode matches bracketed text as the same words in any letter case; substantive
    mode lets a bracket stand in for up to ``MAX_ALTERATION_CHARS`` of different source text.
    """
    if _is_ellipsis(part):
        # Leading and trailing ellipses omit nothing inside the quotation; what they leave
        # out of the sentence is checked as context.
        return ("(.*?)", "omitted", 0) if interior else None
    content = part[1:-1]
    if not _is_substitution(part):
        return f"([{re.escape(content.lower())}{re.escape(content.upper())}])", "altered", 1
    if substantive:
        return f"(.{{0,{MAX_ALTERATION_CHARS}}}?)", "altered", 0
    return f"((?i:{re.escape(content)}))", "altered", 0


def _compile(parts: list[str], *, substantive: bool) -> _Pattern:
    """Build a regex: literal segments are capture groups, edits become constrained gaps."""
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
        interior = any(p.strip() for p in parts[:index]) and any(
            p.strip() for p in parts[index + 1 :]
        )
        edit = _edit_pattern(part, interior, substantive=substantive)
        if edit is not None:
            pattern.append(edit[0])
            kinds.append(edit[1])
            literal_chars += edit[2]
    return _Pattern(re.compile("".join(pattern), re.DOTALL), kinds, literal_chars)


def _match_edited(quote: str, source: NormalizedText) -> QuoteMatch:
    annotated = _SIC.search(quote) is not None
    quote = _SIC.sub("", quote)  # "[sic]" marks an error in the source; it replaces nothing
    parts = _EDIT.split(quote)
    edit_count = len(parts) // 2
    if edit_count == 0 and not annotated:
        return QuoteMatch(QuoteStatus.NOT_FOUND, detail="no exact or normalized match")
    if edit_count > MAX_EDITS:
        return QuoteMatch(QuoteStatus.UNVERIFIABLE, detail=f"more than {MAX_EDITS} edits")
    mechanical = _compile(parts, substantive=False)
    visible = len(_EDIT.sub("", quote).strip())
    if mechanical.literal_chars < max(MIN_LITERAL_CHARS, MIN_LITERAL_FRACTION * visible):
        return QuoteMatch(QuoteStatus.UNVERIFIABLE, detail="too little literal text to verify")
    match = mechanical.regex.search(source.text)
    if match is not None:
        return _result(match, mechanical.kinds, source, substantive=False)
    if any(_is_substitution(part) for part in parts[1::2]):
        permissive = _compile(parts, substantive=True)
        match = permissive.regex.search(source.text)
        if match is not None:
            return _result(match, permissive.kinds, source, substantive=True)
    return QuoteMatch(QuoteStatus.NOT_FOUND, detail="no match with the disclosed edits")


def _clip(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= _CONTEXT_CHARS:
        return text
    return f"{text[:_CONTEXT_CHARS]}... [{len(text) - _CONTEXT_CHARS} more characters]"


def _result(
    match: re.Match[str], kinds: list[str], source: NormalizedText, *, substantive: bool
) -> QuoteMatch:
    spans: dict[str, list[tuple[int, int]]] = {"literal": [], "omitted": [], "altered": []}
    risks: list[str] = []
    if substantive:
        risks.append("bracketed text replaces or adds words that differ from the source")
    for group, kind in enumerate(kinds, start=1):
        start, end = match.span(group)
        if end > start:
            spans[kind].append(source.original_span(start, end))
        omitted = source.text[start:end].strip(_INSIGNIFICANT) if kind == "omitted" else ""
        if omitted:
            risks.append(f"an omission leaves out source text: {_clip(omitted)!r}")
    return QuoteMatch(
        QuoteStatus.ALTERED if risks else QuoteStatus.EDITED,
        matched_spans=tuple(spans["literal"]),
        omitted_spans=tuple(spans["omitted"]),
        altered_spans=tuple(spans["altered"]),
        detail="; ".join(risks),
    )


def _sentence_breaks(paragraph: str) -> list[int]:
    """Offsets at which a new sentence starts."""
    return [
        m.end()
        for m in _SENTENCE_BREAK.finditer(paragraph)
        if not _ABBREVIATION.search(
            paragraph[max(0, m.start() - _MAX_ABBREVIATION) : m.start() + 1].replace("\u2019", "'")
        )
    ]


def _in_context(match: QuoteMatch, paragraph: str, offset: int) -> QuoteMatch:
    """Attach the left-out rest of the source sentence(s); flag a possible qualification."""
    spans = match.matched_spans + match.altered_spans + match.omitted_spans
    start = offset + min(s for s, _ in spans)
    end = offset + max(e for _, e in spans)
    breaks = _sentence_breaks(paragraph)
    first = max((b for b in breaks if b <= start), default=0)
    last = min((b for b in breaks if b >= end), default=len(paragraph))
    context = (paragraph[first:start], paragraph[end:last])
    flagged = [m.group(0) for part in context if (m := _QUALIFIER.search(part))]
    if not flagged:
        return replace(match, context=context)
    return replace(
        match,
        status=QuoteStatus.TRUNCATED,
        context=context,
        detail=(
            f"the quotation leaves out {flagged[0]!r} from the same source sentence"
            f" ({_clip(context[0])!r} ... {_clip(context[1])!r}); review whether it qualifies"
            " the quoted words"
        ),
    )
