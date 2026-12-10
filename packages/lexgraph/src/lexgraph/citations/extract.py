"""Deterministic citation extraction for federal procurement law.

Extraction establishes only that text *has the form of* a citation and normalizes it to a
lookup key. Whether the authority exists, and whether it supports a proposition, are
separate checks (WP08, WP09).

Notes on specific forms:
  * ``48 C.F.R.`` parts 1-53 are the FAR and parts 200-299 are DFARS; they normalize to the
    same keys as ``FAR``/``DFARS`` citations so the two spellings resolve identically.
  * ``Id.`` resolves to the nearest preceding non-``Id.`` citation of any kind, including
    agency-record cites, because GAO decisions routinely use ``Id.`` for record documents.
  * Overlapping matches keep the earliest, then longest. Known limitation: an authority
    named inside a record citation's description (``AR, Tab 12, B-900010 Decision at 3``)
    is not reported separately.
"""

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import NamedTuple

from lexgraph.citations.patterns import B_NUMBER, PATTERNS, REPORTER_KEYS, CitationKind
from lexgraph.common.limits import MAX_DOCUMENT_CHARS
from lexgraph.common.text import normalize_for_matching

_ACQUISITION_CFR_TITLE = 48  # FAR is 48 CFR chapter 1; DFARS is 48 CFR chapter 2
_FAR_PARTS = range(1, 54)
_DFARS_PARTS = range(200, 300)
_MONTH_NUMBERS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


@dataclass(frozen=True, slots=True)
class Citation:
    """A citation found in text. ``start``/``end`` index the *original* text."""

    kind: CitationKind
    start: int
    end: int
    raw: str
    key: str | None
    pinpoint: str | None = None
    b_numbers: tuple[str, ...] = ()
    decision_date: date | None = None
    cpd: str | None = None
    year: int | None = None
    antecedent_index: int | None = None
    warnings: tuple[str, ...] = ()


class _Location(NamedTuple):
    start: int
    end: int
    raw: str


def parse_decision_date(text: str) -> date | None:
    """Parse ``Mar. 13, 2024`` / ``September 12, 2025``; None if not a real calendar date."""
    match = re.fullmatch(r"([A-Za-z]{3})[A-Za-z]*\.?\s(\d{1,2}),\s(\d{4})", text)
    if match is None:
        return None
    month = _MONTH_NUMBERS.get(match.group(1).lower())
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None


def _gao(match: re.Match[str], loc: _Location) -> Citation:
    b_numbers = tuple(b.upper() for b in re.findall(B_NUMBER, match["bnums"]))
    warnings: list[str] = []
    decision_date = None
    if match["date"] is not None:
        decision_date = parse_decision_date(match["date"])
        if decision_date is None:
            warnings.append("invalid decision date")
    cpd_year = match["cpd_year"]
    cpd = f"{cpd_year} CPD ¶ {match['cpd_num']}" if cpd_year is not None else None
    # Pre-2000 CPD volumes ("92-1") carry no full year to compare.
    full_year = cpd_year if cpd_year is not None and cpd_year.isdigit() else None
    if decision_date and full_year and int(full_year) != decision_date.year:
        warnings.append("CPD year differs from decision year")
    if match["pin"] is not None and cpd is None:
        warnings.append("pinpoint without CPD reference")
    return Citation(
        kind=CitationKind.GAO_DECISION,
        start=loc.start,
        end=loc.end,
        raw=loc.raw,
        key=f"gao:{b_numbers[0].lower()}",
        pinpoint=match["pin"],
        b_numbers=b_numbers,
        decision_date=decision_date,
        cpd=cpd,
        warnings=tuple(warnings),
    )


def _regulation(match: re.Match[str], loc: _Location) -> Citation:
    regulation = match["reg"]
    section = match["section"]
    part = int(section.split(".")[0])
    is_far = regulation == "FAR"
    valid_parts = _FAR_PARTS if is_far else _DFARS_PARTS
    warnings = () if part in valid_parts else (f"{regulation} part {part} is out of range",)
    return Citation(
        kind=CitationKind.FAR if is_far else CitationKind.DFARS,
        start=loc.start,
        end=loc.end,
        raw=loc.raw,
        key=f"{regulation.lower()}:{section}",
        warnings=warnings,
    )


def _cfr(match: re.Match[str], loc: _Location) -> Citation:
    title, section = int(match["title"]), match["section"]
    part = int(section.split(".")[0])
    if title == _ACQUISITION_CFR_TITLE and part in _FAR_PARTS:
        kind, key = CitationKind.FAR, f"far:{section}"
    elif title == _ACQUISITION_CFR_TITLE and part in _DFARS_PARTS:
        kind, key = CitationKind.DFARS, f"dfars:{section}"
    else:
        kind, key = CitationKind.CFR, f"cfr:{title}/{section}"
    return Citation(kind=kind, start=loc.start, end=loc.end, raw=loc.raw, key=key)


def _usc(match: re.Match[str], loc: _Location) -> Citation:
    key = f"usc:{int(match['title'])}/{match['section']}"
    return Citation(kind=CitationKind.USC, start=loc.start, end=loc.end, raw=loc.raw, key=key)


def _reporter(match: re.Match[str], loc: _Location) -> Citation:
    reporter = re.sub(r"\s", "", match["reporter"]).lower()
    key = f"rptr:{REPORTER_KEYS[reporter]}/{match['volume']}/{match['page']}"
    year = int(match["year"]) if match["year"] is not None else None
    return Citation(
        kind=CitationKind.REPORTER,
        start=loc.start,
        end=loc.end,
        raw=loc.raw,
        key=key,
        pinpoint=match["pin"],
        year=year,
    )


def _record(match: re.Match[str], loc: _Location) -> Citation:
    tab = match["tab"]
    key = f"record:{match['doc']}" + (f"/tab-{tab}" if tab else "")
    return Citation(
        kind=CitationKind.RECORD,
        start=loc.start,
        end=loc.end,
        raw=loc.raw,
        key=key,
        pinpoint=match["pin"],
    )


def _id_short_form(match: re.Match[str], loc: _Location) -> Citation:
    return Citation(
        kind=CitationKind.ID,
        start=loc.start,
        end=loc.end,
        raw=loc.raw,
        key=None,
        pinpoint=match["pin"],
    )


_BUILDERS = {
    CitationKind.GAO_DECISION: _gao,
    CitationKind.FAR: _regulation,
    CitationKind.CFR: _cfr,
    CitationKind.USC: _usc,
    CitationKind.REPORTER: _reporter,
    CitationKind.RECORD: _record,
    CitationKind.ID: _id_short_form,
}


def _non_overlapping_matches(text: str) -> list[tuple[CitationKind, re.Match[str]]]:
    """All pattern matches, keeping the earliest, then longest, then highest-priority one."""
    candidates = [
        (match.start(), -(match.end() - match.start()), priority, kind, match)
        for priority, (kind, pattern) in enumerate(PATTERNS)
        for match in pattern.finditer(text)
    ]
    candidates.sort(key=lambda item: item[:3])
    selected: list[tuple[CitationKind, re.Match[str]]] = []
    occupied_until = 0
    for start, _neg_length, _priority, kind, match in candidates:
        if start >= occupied_until:
            selected.append((kind, match))
            occupied_until = match.end()
    return selected


def _resolve_short_forms(citations: list[Citation]) -> list[Citation]:
    resolved: list[Citation] = []
    last_full: int | None = None
    for index, citation in enumerate(citations):
        if citation.kind is not CitationKind.ID:
            last_full = index
            resolved.append(citation)
        elif last_full is None:
            warnings = (*citation.warnings, "Id. has no antecedent citation")
            resolved.append(replace(citation, warnings=warnings))
        else:
            antecedent = citations[last_full]
            resolved.append(replace(citation, key=antecedent.key, antecedent_index=last_full))
    return resolved


def extract_citations(text: str) -> list[Citation]:
    """Extract citations from ``text`` in document order."""
    if len(text) > MAX_DOCUMENT_CHARS:
        raise ValueError(f"input exceeds {MAX_DOCUMENT_CHARS} characters")
    norm = normalize_for_matching(text)
    citations = []
    for kind, match in _non_overlapping_matches(norm.text):
        start, end = norm.original_span(match.start(), match.end())
        citations.append(_BUILDERS[kind](match, _Location(start, end, text[start:end])))
    return _resolve_short_forms(citations)
