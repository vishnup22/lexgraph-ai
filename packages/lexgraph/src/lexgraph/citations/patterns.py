"""Citation regular expressions, applied to match-form text (see ``lexgraph.common.text``).

Every quantifier is bounded so that matching time is linear in input length.
"""

import re
from enum import StrEnum


class CitationKind(StrEnum):
    GAO_DECISION = "gao_decision"
    FAR = "far"
    DFARS = "dfars"
    CFR = "cfr"
    USC = "usc"
    REPORTER = "reporter"
    RECORD = "record"
    ID = "id"


MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
# Guards: no letter/digit before "B", and nothing that would extend the number after it.
B_NUMBER = r"(?<![0-9A-Za-z])B-\d{6}(?:\.\d{1,3})?(?![0-9A-Za-z]|\.\d)"
PINPOINT = r"\d{1,4}(?:-\d{1,4})?(?:\s?n\.\s?\d{1,3})?"
_SUBSECTIONS = r"(?:\([a-zA-Z0-9]{1,5}\))*"
_REG_SECTION = rf"\d{{1,3}}(?:\.\d{{1,5}}(?:-\d{{1,5}})?)?{_SUBSECTIONS}"

GAO_DECISION = re.compile(
    rf"(?P<bnums>{B_NUMBER}(?:\s?,\s?{B_NUMBER}){{0,30}}(?:\s(?:et\sal\.))?)"
    rf"(?:\s?,\s(?P<date>{MONTH}\s\d{{1,2}},\s\d{{4}}))?"
    r"(?:\s?,\s(?P<cpd_year>\d{4}|\d{2}-[12])\sCPD\s?¶\s?(?P<cpd_num>\d{1,4}))?"
    rf"(?:\sat\s(?P<pin>{PINPOINT}))?"
)
REGULATION = re.compile(
    r"\b(?P<reg>FAR|DFARS)\s(?:§§?\s?|(?:[Ss]ub)?[Pp]art\s|[Ss]ection\s|[Cc]lause\s)?"
    rf"(?P<section>{_REG_SECTION})"
)
CFR = re.compile(
    r"\b(?P<title>\d{1,2})\sC\.\s?F\.\s?R\.\s(?:§§?\s?|[Pp]arts?\s)?"
    rf"(?P<section>\d{{1,4}}(?:\.\d{{1,5}}(?:-\d{{1,5}})?)?{_SUBSECTIONS})"
)
USC = re.compile(
    r"\b(?P<title>\d{1,2})\sU\.\s?S\.\s?C\.(?:\s?A\.)?\s§§?\s?"
    rf"(?P<section>\d{{1,5}}[a-zA-Z]?(?:-\d{{1,4}})?{_SUBSECTIONS})"
)
REPORTER = re.compile(
    r"\b(?P<volume>\d{1,4})\s"
    r"(?P<reporter>Fed\.\s?Cl\.|Cl\.\s?Ct\.|Ct\.\s?Cl\.|F\.\s?4th|F\.\s?3d|F\.\s?2d"
    r"|F\.\s?Supp\.(?:\s?[23]d)?|U\.\s?S\.|S\.\s?Ct\.)\s"
    r"(?P<page>\d{1,5})(?:\s?,\s?(?P<pin>\d{1,5}(?:-\d{1,5})?))?"
    r"(?:\s?\((?:(?P<court>[A-Z][A-Za-z.]{0,12}(?:\s[A-Z][A-Za-z.]{0,12}){0,3})\s)?"
    r"(?P<year>\d{4})\))?"
)
RECORD = re.compile(
    r"\b(?P<doc>Supp\.\s(?:AR|COS|MOL|Comments|Protest)|Intervenor\sComments"
    r"|AR|COS|MOL|Comments|Protest|Resp\.)"
    r"(?:,\sTab\s(?P<tab>[\w.]{1,12})(?:,\s[^;.()]{1,60}?)?)?"
    rf"\sat\s(?P<pin>{PINPOINT})"
)
ID_SHORT_FORM = re.compile(rf"\b[Ii]d\.(?:\sat\s(?P<pin>{PINPOINT}))?")

# Order is the tie-break priority when two patterns match at the same start and length.
PATTERNS: tuple[tuple[CitationKind, re.Pattern[str]], ...] = (
    (CitationKind.GAO_DECISION, GAO_DECISION),
    (CitationKind.CFR, CFR),
    (CitationKind.FAR, REGULATION),
    (CitationKind.USC, USC),
    (CitationKind.REPORTER, REPORTER),
    (CitationKind.RECORD, RECORD),
    (CitationKind.ID, ID_SHORT_FORM),
)

REPORTER_KEYS = {
    "fed.cl.": "fed-cl",
    "cl.ct.": "cl-ct",
    "ct.cl.": "ct-cl",
    "f.4th": "f4th",
    "f.3d": "f3d",
    "f.2d": "f2d",
    "f.supp.": "f-supp",
    "f.supp.2d": "f-supp-2d",
    "f.supp.3d": "f-supp-3d",
    "u.s.": "us",
    "s.ct.": "s-ct",
}
