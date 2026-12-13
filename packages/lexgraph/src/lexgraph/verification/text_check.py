"""Deterministic check of arbitrary text (LEX-007): no model is called.

Every citation is checked against the snapshot (``check_citations``). Double-quoted
passages are paired within each paragraph of the text (a quotation may wrap onto a new
line; an unbalanced mark is counted, never guessed at). A quotation of at least
``MIN_QUOTE_WORDS`` words is attributed to a citation by fixed rules, in order:

1. the citation whose parenthetical encloses it ('Acme, B-1 (stating "...")');
2. the first citation after it, with no sentence boundary in between ('"..." Acme, B-1');
3. the last citation before it, with no sentence boundary in between ('Acme, B-1, held "..."').

Otherwise it is UNATTRIBUTED and not checked: a wrong attribution would report a genuine
quotation as misquoted. "Id." inherits its antecedent. An attributed quotation is located in
the cited decision's stored text, one paragraph at a time, with ``verify_quotation``.

VERIFIED means found in the decision it is attributed to. A genuine quotation attributed to
the wrong decision is NOT_FOUND there. A quotation that could not be compared (too heavily
edited, or a source that is missing or has no text) is never reported as NOT_FOUND. Nothing
here judges whether a quotation supports the proposition it is cited for.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import partial

from lexgraph.documents.model import DocumentVersion
from lexgraph.verification.citations import (
    CitationCheck,
    CitationStatus,
    DecisionLookup,
    check_citations,
)
from lexgraph.verification.quotes import NEEDS_REVIEW, QuoteMatch, QuoteStatus, verify_quotation

MAX_TEXT_CHARS = 200_000
MAX_QUOTATIONS = 300
MIN_QUOTE_WORDS = 4
_STRAIGHT = re.compile(r'"([^"]+)"')
_CURLY = re.compile(r"“([^“”]+)”")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
# A sentence ends at . ! or ? (optionally closed by a quotation mark or parenthesis) before
# a capitalized word; "Corp., B-1" and "v. United" do not end one.
_SENTENCE_END = re.compile(r"[.!?][\"”’)]*\s+(?=[\"“(]?[A-Z])")
_UNCONFIRMED = frozenset({CitationStatus.NOT_IN_CORPUS, CitationStatus.OUTSIDE_CORPUS})

VersionLoader = Callable[[Sequence[str]], Awaitable[list[DocumentVersion]]]


class QuotationStatus(StrEnum):
    VERIFIED = "verified"  # found in the cited decision (exact, normalized or marked edit)
    NEEDS_REVIEW = "needs_review"  # found, but altered or missing part of its sentence
    NOT_FOUND = "not_found"  # not in the decision it is attributed to
    UNVERIFIABLE = "unverifiable"  # could not be compared (e.g. too heavily edited)
    SOURCE_UNAVAILABLE = "source_unavailable"  # the cited source is not in the corpus
    UNATTRIBUTED = "unattributed"  # no citation it can be tied to: not checked
    TOO_SHORT = "too_short"  # under MIN_QUOTE_WORDS words (often a term): not checked


@dataclass(frozen=True, slots=True)
class QuotationCheck:
    quote: str
    start: int  # offsets of the quoted words in the checked text
    end: int
    status: QuotationStatus
    attributed_to: str | None = None  # the citation's raw text
    match: QuoteStatus | None = None
    paragraph_id: str | None = None  # where it was found (or best located)
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TextCheck:
    citations: tuple[CitationCheck, ...]
    quotations: tuple[QuotationCheck, ...]
    quotations_not_checked: int  # beyond MAX_QUOTATIONS: reported, never silently skipped
    unpaired_marks: int  # paragraphs whose quotation marks do not pair up


@dataclass(frozen=True, slots=True)
class Quote:
    text: str
    start: int
    end: int
    paragraph: tuple[int, int]  # bounds of its paragraph in the checked text


def _paragraphs(text: str) -> list[tuple[int, int]]:
    breaks = list(_PARAGRAPH_BREAK.finditer(text))
    starts = [0, *(m.end() for m in breaks)]
    ends = [*(m.start() for m in breaks), len(text)]
    return list(zip(starts, ends, strict=True))


def find_quotations(text: str) -> tuple[list[Quote], int]:
    """Quotations paired within each paragraph, and the number of paragraphs whose marks do
    not pair up (their quotations are not guessed at)."""
    quotes: list[Quote] = []
    unpaired = 0
    for start, end in _paragraphs(text):
        part = text[start:end]
        straight = part.count('"') % 2 == 0
        curly = part.count("“") == part.count("”")
        unpaired += (not straight) + (not curly)
        found = [m for m in _STRAIGHT.finditer(part)] if straight else []
        found += [m for m in _CURLY.finditer(part)] if curly else []
        for match in sorted(found, key=lambda m: m.start()):
            quotes.append(
                Quote(match.group(1), start + match.start(1), start + match.end(1), (start, end))
            )
    return quotes, unpaired


def _no_sentence_end(text: str) -> bool:
    return _SENTENCE_END.search(text) is None


def _enclosing(text: str, quote: Quote, checks: Sequence[CitationCheck]) -> CitationCheck | None:
    """The citation directly before a parenthetical that encloses the quotation."""
    start, _end = quote.paragraph
    opening = text.rfind("(", start, quote.start)
    if opening < 0 or ")" in text[opening : quote.start]:
        return None
    before = [c for c in checks if start <= c.citation.start and c.citation.end <= opening]
    if before and not text[before[-1].citation.end : opening].strip(" ,"):
        return before[-1]
    return None


def attribute(text: str, quote: Quote, checks: Sequence[CitationCheck]) -> CitationCheck | None:
    """The citation a quotation is attributed to (rules in the module docstring)."""
    enclosing = _enclosing(text, quote, checks)
    if enclosing is not None:
        return enclosing
    start, end = quote.paragraph
    after = [c for c in checks if quote.end <= c.citation.start < end]
    if after and _no_sentence_end(text[quote.end : after[0].citation.start]):
        return after[0]
    before = [c for c in checks if start <= c.citation.start and c.citation.end <= quote.start]
    if before and _no_sentence_end(text[before[-1].citation.end : quote.start]):
        return before[-1]
    return None


def _rank(match: QuoteMatch) -> int:
    if match.verified:
        return 0
    if match.status in NEEDS_REVIEW:
        return 1
    return 2 if match.status is QuoteStatus.UNVERIFIABLE else 3


def _best(quote: str, versions: Sequence[DocumentVersion]) -> tuple[QuoteMatch, str] | None:
    """The best location of ``quote`` in any paragraph of the given versions."""
    best: tuple[int, QuoteMatch, str] | None = None
    for version in versions:
        for paragraph in version.paragraphs:
            match = verify_quotation(quote, paragraph.text)
            rank = _rank(match)
            if rank == 0:
                return match, paragraph.paragraph_id
            if best is None or rank < best[0]:
                best = (rank, match, paragraph.paragraph_id)
    return (best[1], best[2]) if best else None


_STATUS = {
    0: QuotationStatus.VERIFIED,
    1: QuotationStatus.NEEDS_REVIEW,
    2: QuotationStatus.UNVERIFIABLE,
    3: QuotationStatus.NOT_FOUND,
}


def _check_quote(
    quote: Quote, cited: CitationCheck | None, versions: dict[str, DocumentVersion]
) -> QuotationCheck:
    result = partial(QuotationCheck, quote.text, quote.start, quote.end)
    if len(quote.text.split()) < MIN_QUOTE_WORDS:
        return result(QuotationStatus.TOO_SHORT)
    if cited is None:
        return result(QuotationStatus.UNATTRIBUTED, detail="no citation it can be tied to")
    raw = cited.citation.raw
    sources = [versions[m.version_id] for m in cited.matches if m.version_id in versions]
    found = (
        _best(quote.text, sources) if cited.status is not CitationStatus.NOT_AN_AUTHORITY else None
    )
    if found is None:
        detail = f"the cited source is not in the corpus or has no text ({cited.status.value})"
        return result(QuotationStatus.SOURCE_UNAVAILABLE, raw, detail=detail)
    match, paragraph_id = found
    status = _STATUS[_rank(match)]
    if status is QuotationStatus.NOT_FOUND and cited.status in _UNCONFIRMED:
        # Part of the citation (e.g. one of several dockets) is not in the corpus: the
        # quotation may come from it, so it could not be checked.
        detail = "not in the cited decisions available; part of the citation is not in the corpus"
        return result(QuotationStatus.SOURCE_UNAVAILABLE, raw, match.status, paragraph_id, detail)
    detail = match.detail or (
        "not in the cited decision" if status is QuotationStatus.NOT_FOUND else ""
    )
    return result(status, raw, match.status, paragraph_id, detail)


def _check_all(
    attributed: Sequence[tuple[Quote, CitationCheck | None]],
    versions: dict[str, DocumentVersion],
) -> tuple[QuotationCheck, ...]:
    return tuple(_check_quote(q, c, versions) for q, c in attributed)


async def check_text(text: str, lookup: DecisionLookup, load: VersionLoader) -> TextCheck:
    """Check every citation and quotation in ``text`` (at most MAX_TEXT_CHARS). The
    CPU-bound matching runs in a worker thread, off the event loop."""
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text exceeds {MAX_TEXT_CHARS} characters")
    checks = await check_citations(text, lookup)
    quotes, unpaired = find_quotations(text)
    checked = quotes[:MAX_QUOTATIONS]
    attributed = [(q, attribute(text, q, checks)) for q in checked]
    wanted = {m.version_id for _q, c in attributed if c is not None for m in c.matches}
    versions = {v.version_id: v for v in await load(sorted(wanted))}  # PUBLIC only
    results = await asyncio.to_thread(_check_all, attributed, versions)
    return TextCheck(
        citations=tuple(checks),
        quotations=results,
        quotations_not_checked=len(quotes) - len(checked),
        unpaired_marks=unpaired,
    )
