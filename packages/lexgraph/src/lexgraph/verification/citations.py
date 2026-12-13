"""Deterministic citation existence and consistency checks against the corpus snapshot.

Existence is a different question from support (principle 4); this module answers only
existence and identity: does the cited authority exist in the snapshot, and is it the
authority the text names (case name, decision date)? It never claims an authority does not
exist: a GAO citation absent from the snapshot is NOT_IN_CORPUS, because corpus coverage is
limited, and kinds with no corpus at all (regulations, statutes, court reporters) are
OUTSIDE_CORPUS.

Identity: when a case name is written immediately before a GAO citation ("Acme Corp.,
B-900010"), it must be a matching record's title, or one party of a multi-party title
("Alpha Inc.; Beta LLC"), word for word. Case, punctuation, a leading "Matter of", a
trailing parenthetical and the standard abbreviations in ``_ABBREVIATIONS`` ("Corp." for
"Corporation") are ignored. The name must also start where the title starts: the words
before it must end at a comma, a sentence boundary or a citation signal or preposition
("See", "in", ...). Otherwise:

* NAME_AMBIGUOUS: the stated name may refer to the record but software cannot confirm it:
  another capitalized word precedes it ("Alpha Beta Corp." for "Beta Corp." could be a
  different, longer name), it abbreviates a title word in a non-standard way ("Mfg." for
  "Manufacturing"), or it differs only in an entity designator ("Acme" for "Acme Inc.").
* NAME_MISMATCH: the stated name is different.

Neither is accepted; both are left for human review.
"""

import re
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
    NAME_MISMATCH = "name_mismatch"  # in the snapshot, but stated case name differs
    NAME_AMBIGUOUS = "name_ambiguous"  # in the snapshot; stated name cannot be confirmed
    NOT_IN_CORPUS = "not_in_corpus"  # GAO citation not found in the snapshot
    OUTSIDE_CORPUS = "outside_corpus"  # no corpus for this kind yet: existence unknown
    UNRESOLVED_SHORT_FORM = "unresolved_short_form"  # "Id." with no antecedent
    NOT_AN_AUTHORITY = "not_an_authority"  # record citation (AR, COS, ...)


ACCEPTABLE = frozenset({CitationStatus.VERIFIED, CitationStatus.NOT_AN_AUTHORITY})
_NAME_WINDOW = 200
_SIGNAL_END = re.compile(
    r"\b(?:see|also|generally|cf|e\.g|i\.e|accord|compare|contra)\W*$", re.IGNORECASE
)
_TRAILING_PARENTHETICAL = re.compile(r"\s*\([^()]*\)\s*$")
# Standard abbreviations of entity words in case names (Bluebook table T6 subset), plus
# GAO's "Recon." for reconsideration decisions.
_ABBREVIATIONS = {
    "association": "assn",
    "associates": "assocs",
    "company": "co",
    "corporation": "corp",
    "government": "govt",
    "incorporated": "inc",
    "international": "intl",
    "limited": "ltd",
    "reconsideration": "recon",
    "services": "servs",
    "systems": "sys",
    "technologies": "techs",
    "technology": "tech",
}
_MATTER_OF = re.compile(r"^\s*matter\s+of\b\s*:?", re.IGNORECASE)
_TOKEN = re.compile(r"[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*")  # "L.L.C" is one token
_DESIGNATORS = frozenset({"inc", "corp", "co", "llc", "ltd", "lp", "llp", "plc", "pc", "pllc"})
# Words that may directly precede a case name without being part of it. Connectors that
# occur inside names ("and", "of", "&", "for") are deliberately absent.
_LEADS = frozenset(
    {"see", "also", "cf", "eg", "accord", "compare", "contra", "generally", "but"}
    | {"in", "on", "under", "by", "from", "with", "citing", "quoting", "the"}
)
_NAME_RANK = (
    CitationStatus.VERIFIED,
    CitationStatus.NAME_AMBIGUOUS,
    CitationStatus.NAME_MISMATCH,
)
# Where the text before a stated name ends: punctuation, or a sentence-ending period after a
# lower-case word or a number ("at 4. Acme"), but not after "Corp.", "Inc." or "v.", or a
# closing quotation mark after sentence punctuation ('... possible." Acme Corp., B-...').
_BEFORE_NAME = re.compile(r"[;:(\n]|(?:\b(?!v\.)[a-z]+|\d)\.\s|[.?!,][\"\u201d\u2019']\s")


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
        return self.status in ACCEPTABLE


def _word(token: str) -> str:
    """A comparable name word: "L.L.C." and "LLC" match, as do "Corp." and "Corporation"."""
    word = token.casefold().replace(".", "")
    return _ABBREVIATIONS.get(word, word)


def _words(text: str) -> list[str]:
    return [_word(t) for t in _TOKEN.findall(text)]


def _stated_name(text: str, citation: Citation) -> str | None:
    """The case name written immediately before a citation ("Acme Corp., B-900010"), if any.

    None when no name precedes it ("in B-900010", "See, e.g., B-900010")."""
    before = text[max(0, citation.start - _NAME_WINDOW) : citation.start].rstrip()
    if not before.endswith(","):
        return None
    head = _BEFORE_NAME.split(before[:-1])[-1].strip()  # within the sentence or clause
    head = _MATTER_OF.sub("", head).strip()
    if not _words(head) or _SIGNAL_END.search(head):
        return None
    return head


def _core(words: list[str]) -> list[str]:
    """Words without trailing entity designators ("Acme Corp." -> "Acme")."""
    end = len(words)
    while end and words[end - 1] in _DESIGNATORS:
        end -= 1
    return words[:end]


def _abbreviates(short: str, full: str) -> bool:
    """Same word, or a possible abbreviation: same first letter, letters in order ("mfg")."""
    letters = iter(full)
    return short == full or (short[:1] == full[:1] and all(c in letters for c in short))


def _party_status(stated: str, party: str) -> CitationStatus:
    tokens = list(_TOKEN.finditer(stated))
    words, expected = [_word(t.group()) for t in tokens], _words(party)
    status = CitationStatus.VERIFIED
    if words[-len(expected) :] != expected:
        status = CitationStatus.NAME_AMBIGUOUS
        words, expected = _core(words), _core(expected)
        tail = words[-len(expected) :]
        if not expected or len(tail) < len(expected) or not all(map(_abbreviates, tail, expected)):
            return CitationStatus.NAME_MISMATCH
    start = len(words) - len(expected)
    if start:
        previous, first = tokens[start - 1], tokens[start]
        if (
            _word(previous.group()) not in _LEADS
            and "," not in stated[previous.end() : first.start()]
        ):
            return CitationStatus.NAME_AMBIGUOUS  # possibly part of a longer, different name
    return status


def _name_status(stated: str, title: str) -> CitationStatus:
    core = _MATTER_OF.sub("", _TRAILING_PARENTHETICAL.sub("", title))
    parties = [p for p in core.split(";") if _words(p)]
    statuses = [_party_status(stated, p) for p in parties] or [CitationStatus.NAME_MISMATCH]
    return min(statuses, key=_NAME_RANK.index)


def _check_gao(
    citation: Citation, found: Mapping[str, list[DecisionRecord]], stated: str | None
) -> CitationCheck:
    records = {r.version_id: r for docket in citation.b_numbers for r in found.get(docket, [])}
    matches = tuple(records[v] for v in sorted(records))
    issues = list(citation.warnings)
    missing = [d for d in citation.b_numbers if not found.get(d)]
    if missing:  # one real docket never vouches for another, made-up one
        issues.append(f"not in the corpus: {', '.join(missing)}")
        return CitationCheck(citation, CitationStatus.NOT_IN_CORPUS, matches, tuple(issues))
    status = CitationStatus.VERIFIED
    if stated is not None:  # the stated name must fit a record of every cited docket
        per_docket = [
            min((_name_status(stated, r.title) for r in found[d]), key=_NAME_RANK.index)
            for d in citation.b_numbers
        ]
        status = max(per_docket, key=_NAME_RANK.index)
    if status is not CitationStatus.VERIFIED:
        titles = " | ".join(sorted({m.title for m in matches}))
        verb = "differs from" if status is CitationStatus.NAME_MISMATCH else "is not confirmed by"
        issues.append(f"cited name {stated!r} {verb} the corpus title ({titles})")
    if citation.decision_date is not None:
        dates = {m.decision_date for m in matches}
        if any(
            citation.decision_date not in {r.decision_date for r in found[d]}
            for d in citation.b_numbers
        ):
            stored = ", ".join(sorted(str(d) for d in dates))
            issues.append(f"cited date {citation.decision_date} differs from corpus ({stored})")
            if status is CitationStatus.VERIFIED:
                status = CitationStatus.METADATA_MISMATCH
    return CitationCheck(citation, status, matches, tuple(issues))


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
            checks.append(_check_gao(citation, found, _stated_name(text, citation)))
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
