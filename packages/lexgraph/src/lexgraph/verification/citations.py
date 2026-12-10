"""Deterministic citation existence and consistency checks against the corpus snapshot.

Existence is a different question from support (principle 4); this module answers only
existence and metadata consistency. It never claims an authority does not exist: a GAO
citation absent from the snapshot is NOT_IN_CORPUS, because corpus coverage is limited, and
kinds with no corpus at all (regulations, statutes, court reporters) are OUTSIDE_CORPUS.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

from lexgraph.citations.extract import Citation, extract_citations
from lexgraph.citations.patterns import CitationKind


class CitationStatus(StrEnum):
    VERIFIED = "verified"  # in the snapshot, and stated metadata matches
    METADATA_MISMATCH = "metadata_mismatch"  # in the snapshot, but stated date differs
    NOT_IN_CORPUS = "not_in_corpus"  # GAO citation not found in the snapshot
    OUTSIDE_CORPUS = "outside_corpus"  # no corpus for this kind yet: existence unknown
    UNRESOLVED_SHORT_FORM = "unresolved_short_form"  # "Id." with no antecedent
    NOT_AN_AUTHORITY = "not_an_authority"  # record citation (AR, COS, ...)


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    document_id: str
    version_id: str
    docket_numbers: tuple[str, ...]
    decision_date: date | None
    title: str


class DecisionLookup(Protocol):
    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        """Records in the active snapshot for each docket number (upper-case, e.g. B-900010)."""
        ...


@dataclass(frozen=True, slots=True)
class CitationCheck:
    citation: Citation
    status: CitationStatus
    matches: tuple[DecisionRecord, ...] = ()
    issues: tuple[str, ...] = ()

    @property
    def acceptable(self) -> bool:
        return self.status in (CitationStatus.VERIFIED, CitationStatus.NOT_AN_AUTHORITY)


def _check_gao(citation: Citation, found: Mapping[str, list[DecisionRecord]]) -> CitationCheck:
    records = {r.version_id: r for docket in citation.b_numbers for r in found.get(docket, [])}
    matches = tuple(records[v] for v in sorted(records))
    issues = list(citation.warnings)
    if not matches:
        return CitationCheck(citation, CitationStatus.NOT_IN_CORPUS, issues=tuple(issues))
    if citation.decision_date is not None:
        dates = {m.decision_date for m in matches}
        if citation.decision_date not in dates:
            stored = ", ".join(sorted(str(d) for d in dates))
            issues.append(f"cited date {citation.decision_date} differs from corpus ({stored})")
            return CitationCheck(citation, CitationStatus.METADATA_MISMATCH, matches, tuple(issues))
    return CitationCheck(citation, CitationStatus.VERIFIED, matches, tuple(issues))


async def check_citations(text: str, lookup: DecisionLookup) -> list[CitationCheck]:
    """Extract every citation in ``text`` and check it. Short forms inherit their antecedent."""
    citations = extract_citations(text)
    dockets = sorted(
        {d for c in citations if c.kind is CitationKind.GAO_DECISION for d in c.b_numbers}
    )
    found = await lookup.find_dockets(dockets) if dockets else {}
    checks: list[CitationCheck] = []
    for citation in citations:
        if citation.kind is CitationKind.GAO_DECISION:
            checks.append(_check_gao(citation, found))
        elif citation.kind is CitationKind.RECORD:
            checks.append(CitationCheck(citation, CitationStatus.NOT_AN_AUTHORITY))
        elif citation.kind is CitationKind.ID:
            if citation.antecedent_index is None:
                checks.append(CitationCheck(citation, CitationStatus.UNRESOLVED_SHORT_FORM))
            else:
                antecedent = checks[citation.antecedent_index]
                checks.append(CitationCheck(citation, antecedent.status, antecedent.matches))
        else:
            checks.append(CitationCheck(citation, CitationStatus.OUTSIDE_CORPUS))
    return checks
