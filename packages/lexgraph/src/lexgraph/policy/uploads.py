"""Admission of user-supplied text: refused uploads are quarantined, never stored.

An upload is admitted only if it is undamaged text. The checks are deterministic and never
repair anything: a brief checked after silent repair would not be the brief the attorney
holds. The refusal names the reasons and the text's SHA-256 and size, so the uploader can
identify the file; it never quotes the content.
"""

import re

from lexgraph.common.errors import PolicyViolationError
from lexgraph.common.hashing import sha256_text
from lexgraph.documents.quality import damage_findings

# Invisible characters that make text display in another order than it is stored, so that
# "100 - 200" reads "200 - 100": right-to-left marks, embeddings, overrides and isolates.
# U+202D is refused with them: it reverses right-to-left text. Left-to-right ones are harmless.
_BIDI_REORDERING = re.compile("[\u061c\u200f\u202b\u202d\u202e\u2067]")
_FILE_SIGNATURES = {"%PDF-": "PDF", "PK\x03\x04": "ZIP or Office", "{\\rtf": "RTF"}


class UploadQuarantinedError(PolicyViolationError):
    """The upload is not undamaged text. Nothing of it was stored."""


def upload_problems(text: str) -> list[str]:
    start = text.lstrip()
    problems = [
        f"the content is a {kind} file, not text"
        for signature, kind in _FILE_SIGNATURES.items()
        if start.startswith(signature)
    ]
    problems += [finding.detail for finding in damage_findings(text)]
    reordering = len(_BIDI_REORDERING.findall(text))
    if reordering:
        problems.append(
            f"{reordering} invisible bidirectional control characters that can display the text"
            " in another order than it is stored"
        )
    return problems


def admit_upload(text: str) -> None:
    problems = upload_problems(text)
    if problems:
        raise UploadQuarantinedError(
            f"upload quarantined ({'; '.join(problems)}); nothing was stored;"
            f" sha256 {sha256_text(text)}, {len(text)} characters"
        )
