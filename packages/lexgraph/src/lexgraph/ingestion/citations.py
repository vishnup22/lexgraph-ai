"""Citation occurrences for a document version, anchored to paragraphs.

Citations are extracted per *region*: the body (all non-footnote paragraphs, in order) is
one region and every footnote is its own region. ``Id.`` therefore resolves only within its
region; an ``Id.`` that opens a footnote is reported as unresolved instead of being
silently linked to the last citation of the body text, which would usually be wrong.
"""

from dataclasses import dataclass, replace

from lexgraph.citations.extract import Citation, extract_citations
from lexgraph.documents.model import DocumentVersion, Paragraph, ParagraphKind


@dataclass(frozen=True, slots=True)
class CitationOccurrence:
    """A citation located in a version. Citation offsets index the version's raw text."""

    paragraph_id: str
    citation: Citation


def _regions(version: DocumentVersion) -> list[tuple[Paragraph, ...]]:
    body = tuple(p for p in version.paragraphs if p.kind is not ParagraphKind.FOOTNOTE)
    footnotes = [(p,) for p in version.paragraphs if p.kind is ParagraphKind.FOOTNOTE]
    return ([body] if body else []) + footnotes


def _locate(version: DocumentVersion, citation: Citation) -> CitationOccurrence:
    paragraph = version.paragraph_at_offset(citation.start)
    if paragraph is None:  # pragma: no cover - extraction never starts on separator whitespace
        raise AssertionError(f"citation at {citation.start} lies outside every paragraph")
    if citation.end > paragraph.end:
        citation = replace(
            citation, warnings=(*citation.warnings, "citation spans a paragraph boundary")
        )
    return CitationOccurrence(paragraph_id=paragraph.paragraph_id, citation=citation)


def extract_version_citations(version: DocumentVersion) -> tuple[CitationOccurrence, ...]:
    occurrences: list[CitationOccurrence] = []
    for region in _regions(version):
        region_start, region_end = region[0].start, region[-1].end
        base_index = len(occurrences)
        for citation in extract_citations(version.raw_text[region_start:region_end]):
            antecedent = citation.antecedent_index
            shifted = replace(
                citation,
                start=citation.start + region_start,
                end=citation.end + region_start,
                antecedent_index=None if antecedent is None else antecedent + base_index,
            )
            occurrences.append(_locate(version, shifted))
    return tuple(occurrences)
