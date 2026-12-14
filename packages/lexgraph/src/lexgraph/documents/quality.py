"""Parse-quality validation. A version with any ERROR finding must be quarantined.

Checks are deterministic and explain themselves; none of them repair text.
"""

import re
from collections import Counter
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.limits import MAX_DOCUMENT_CHARS
from lexgraph.documents.model import DocumentVersion, ParagraphKind

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class QualityCheck(StrEnum):
    TOO_SHORT = "too_short"
    TOO_LONG = "too_long"
    NO_BODY = "no_body"
    REPLACEMENT_CHARACTERS = "replacement_characters"
    CONTROL_CHARACTERS = "control_characters"
    DANGLING_FOOTNOTE_REFERENCE = "dangling_footnote_reference"
    UNREFERENCED_FOOTNOTE = "unreferenced_footnote"
    DUPLICATE_FOOTNOTE_NUMBER = "duplicate_footnote_number"


class QualityFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: QualityCheck
    severity: Severity
    detail: str


class QualityThresholds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_text_chars: int = Field(default=500, ge=1)
    max_text_chars: int = Field(default=MAX_DOCUMENT_CHARS, ge=1, le=MAX_DOCUMENT_CHARS)


class QualityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str
    findings: tuple[QualityFinding, ...]

    @property
    def passed(self) -> bool:
        return all(finding.severity is not Severity.ERROR for finding in self.findings)


def damage_findings(text: str) -> list[QualityFinding]:
    """Signs that the text was damaged before it reached us, or is not text."""
    findings: list[QualityFinding] = []
    replacements = text.count("�")
    if replacements:
        findings.append(
            QualityFinding(
                check=QualityCheck.REPLACEMENT_CHARACTERS,
                severity=Severity.ERROR,
                detail=f"{replacements} U+FFFD characters indicate encoding damage",
            )
        )
    controls = len(_CONTROL_CHARS.findall(text))
    if controls:
        findings.append(
            QualityFinding(
                check=QualityCheck.CONTROL_CHARACTERS,
                severity=Severity.ERROR,
                detail=f"{controls} control characters indicate extraction damage",
            )
        )
    return findings


def _text_findings(version: DocumentVersion, thresholds: QualityThresholds) -> list[QualityFinding]:
    findings: list[QualityFinding] = []
    text_chars = len(version.raw_text.strip())
    if text_chars < thresholds.min_text_chars:
        findings.append(
            QualityFinding(
                check=QualityCheck.TOO_SHORT,
                severity=Severity.ERROR,
                detail=f"{text_chars} characters; minimum is {thresholds.min_text_chars}",
            )
        )
    total_chars = len(version.raw_text)
    if total_chars > thresholds.max_text_chars:
        findings.append(
            QualityFinding(
                check=QualityCheck.TOO_LONG,
                severity=Severity.ERROR,
                detail=f"{total_chars} characters; maximum is {thresholds.max_text_chars}",
            )
        )
    if not any(p.kind is ParagraphKind.BODY for p in version.paragraphs):
        findings.append(
            QualityFinding(
                check=QualityCheck.NO_BODY,
                severity=Severity.ERROR,
                detail="no body paragraphs",
            )
        )
    return findings + damage_findings(version.raw_text)


def _footnote_findings(version: DocumentVersion) -> list[QualityFinding]:
    numbers = Counter(
        p.footnote_number for p in version.paragraphs if p.footnote_number is not None
    )
    references = {
        ref
        for p in version.paragraphs
        if p.kind is not ParagraphKind.FOOTNOTE
        for ref in p.footnote_refs
    }
    findings = [
        QualityFinding(
            check=QualityCheck.DUPLICATE_FOOTNOTE_NUMBER,
            severity=Severity.ERROR,
            detail=f"footnote [{number}] appears {count} times",
        )
        for number, count in sorted(numbers.items())
        if count > 1
    ]
    findings += [
        QualityFinding(
            check=QualityCheck.DANGLING_FOOTNOTE_REFERENCE,
            severity=Severity.WARNING,
            detail=f"reference [{ref}] has no footnote text",
        )
        for ref in sorted(references - numbers.keys())
    ]
    findings += [
        QualityFinding(
            check=QualityCheck.UNREFERENCED_FOOTNOTE,
            severity=Severity.WARNING,
            detail=f"footnote [{number}] is never referenced",
        )
        for number in sorted(numbers.keys() - references)
    ]
    return findings


def assess_quality(
    version: DocumentVersion, thresholds: QualityThresholds | None = None
) -> QualityReport:
    limits = thresholds or QualityThresholds()
    findings = _text_findings(version, limits) + _footnote_findings(version)
    return QualityReport(version_id=version.version_id, findings=tuple(findings))
