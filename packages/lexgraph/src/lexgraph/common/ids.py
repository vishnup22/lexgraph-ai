"""Stable identifier grammar.

  document id   <source>:<key>                       e.g. ``gao:b-900001.2``
  version id    <document id>@<sha256 prefix 16>     pins exact source text
  paragraph id  <version id>#p<ordinal>              ordinal is 1-based
  evidence id   <paragraph id>[:<start>-<end>]       optional char span inside paragraph

Document ids are derived from the source system's own key, not from content, so a
document keeps its id across re-acquisition. Version ids are content-addressed, so any
change to source text produces a new version and never silently rewrites old evidence.
"""

import re
from dataclasses import dataclass

from lexgraph.common.errors import InvalidIdentifierError
from lexgraph.common.limits import MAX_PARAGRAPH_ORDINAL
from lexgraph.common.text import normalize_for_matching

_SOURCE = r"[a-z][a-z0-9_]{1,31}"
_KEY = r"[a-z0-9][a-z0-9._/\-]{0,199}"
_DOC = rf"{_SOURCE}:{_KEY}"
_VERSION = rf"{_DOC}@[0-9a-f]{{16}}"
_PARA = rf"{_VERSION}#p[1-9][0-9]{{0,5}}"
_EVIDENCE_RE = re.compile(
    rf"(?P<paragraph>(?P<version>(?P<document>{_DOC})@[0-9a-f]{{16}})#p(?P<ordinal>[1-9][0-9]{{0,5}}))"
    r"(?::(?P<start>0|[1-9][0-9]{0,6})-(?P<end>[1-9][0-9]{0,6}))?"
)
_SOURCE_RE = re.compile(_SOURCE)
_DOC_RE = re.compile(_DOC)
_VERSION_RE = re.compile(_VERSION)
_PARA_RE = re.compile(_PARA)


def normalize_source_key(raw_key: str) -> str:
    """Normalize a source system's key: typographic normalization, lowercase, spaces -> '-'."""
    key = normalize_for_matching(raw_key).text.strip().lower().replace(" ", "-")
    if not re.fullmatch(_KEY, key):
        raise InvalidIdentifierError(f"source key {raw_key!r} normalizes to invalid key {key!r}")
    return key


def make_document_id(source_system: str, raw_key: str) -> str:
    if not _SOURCE_RE.fullmatch(source_system):
        raise InvalidIdentifierError(f"invalid source system {source_system!r}")
    return f"{source_system}:{normalize_source_key(raw_key)}"


def make_version_id(document_id: str, content_sha256: str) -> str:
    if not _DOC_RE.fullmatch(document_id):
        raise InvalidIdentifierError(f"invalid document id {document_id!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", content_sha256):
        raise InvalidIdentifierError("content hash must be a lowercase hex SHA-256 digest")
    return f"{document_id}@{content_sha256[:16]}"


def make_paragraph_id(version_id: str, ordinal: int) -> str:
    if not _VERSION_RE.fullmatch(version_id):
        raise InvalidIdentifierError(f"invalid version id {version_id!r}")
    if not 1 <= ordinal <= MAX_PARAGRAPH_ORDINAL:
        raise InvalidIdentifierError(f"paragraph ordinal must be 1..{MAX_PARAGRAPH_ORDINAL}")
    return f"{version_id}#p{ordinal}"


def make_evidence_id(paragraph_id: str, start: int | None = None, end: int | None = None) -> str:
    if not _PARA_RE.fullmatch(paragraph_id):
        raise InvalidIdentifierError(f"invalid paragraph id {paragraph_id!r}")
    if start is None and end is None:
        return paragraph_id
    if start is None or end is None or not 0 <= start < end:
        raise InvalidIdentifierError(f"invalid evidence span {start}-{end}")
    return f"{paragraph_id}:{start}-{end}"


@dataclass(frozen=True, slots=True)
class ParsedEvidenceId:
    evidence_id: str
    document_id: str
    version_id: str
    paragraph_id: str
    ordinal: int
    start: int | None
    end: int | None


def parse_evidence_id(evidence_id: str) -> ParsedEvidenceId:
    """Parse an evidence id. Grammar only; existence is checked by the evidence registry."""
    match = _EVIDENCE_RE.fullmatch(evidence_id)
    if match is None:
        raise InvalidIdentifierError(f"malformed evidence id {evidence_id!r}")
    start = int(match["start"]) if match["start"] is not None else None
    end = int(match["end"]) if match["end"] is not None else None
    if start is not None and end is not None and start >= end:
        raise InvalidIdentifierError(f"empty or inverted evidence span in {evidence_id!r}")
    return ParsedEvidenceId(
        evidence_id=evidence_id,
        document_id=match["document"],
        version_id=match["version"],
        paragraph_id=match["paragraph"],
        ordinal=int(match["ordinal"]),
        start=start,
        end=end,
    )
