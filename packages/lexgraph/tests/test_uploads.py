"""Upload admission (LEX-012): damaged or disguised content is refused, with reasons."""

import pytest

from lexgraph.common.hashing import sha256_text
from lexgraph.policy.uploads import UploadQuarantinedError, admit_upload, upload_problems


@pytest.mark.parametrize(
    "text",
    [
        "Plain text.\r\nSecond line\twith a tab and a form feed\f.",
        "“Curly” quotes, § 9.505, ¶ 12, em—dash, naïve, 中文",
        "This brief discusses the %PDF- header and {\\rtf as words.",
        "\u202aembedding copied from a Windows path\u202c",  # displays as stored
        "left-to-right mark\u200e and isolate \u2066100 - 200\u2069",  # displays as stored
    ],
)
def test_undamaged_text_is_admitted(text: str) -> None:
    assert upload_problems(text) == []
    admit_upload(text)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("a\x00b", "1 control characters"),
        ("a\x1bb\x7f", "2 control characters"),
        ("caf\ufffd", "U+FFFD"),
        ("\u202d100\u202e", "2 invisible bidirectional"),
        # Review finding, and more. Measured in Chromium: each shows "100 - 200" as "200 - 100".
        *((mark + "100 - 200", "1 invisible bidi") for mark in "\u061c\u200f\u202b\u202e\u2067"),
        ("\n  %PDF-1.4", "PDF file"),
        ("PK\x03\x04word", "ZIP or Office file"),
        ("{\\rtf1\\ansi", "RTF file"),
    ],
)
def test_damaged_text_is_refused_with_its_reason(text: str, reason: str) -> None:
    with pytest.raises(UploadQuarantinedError, match=reason.replace("+", r"\+")) as refused:
        admit_upload(text)
    assert sha256_text(text) in str(refused.value)
    assert text not in str(refused.value)


def test_every_problem_is_reported_at_once() -> None:
    assert len(upload_problems("PK\x03\x04\ufffd\u202e")) == 4
