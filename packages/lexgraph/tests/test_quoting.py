"""Quotation scanning for verifying model output against its sources (review regressions)."""

import pytest

from lexgraph.agents.summary import quotations_hold
from lexgraph.common.quoting import quoted_passages

SOURCE = "The protest is denied because the agency's evaluation was reasonable."


@pytest.mark.parametrize(
    ("text", "passages"),
    [
        ("no quotes, the agency's view", []),
        ('He said "no" and "the claim is barred".', ["no", "the claim is barred"]),
        ("He said “a “b” c”.", ["b", "a “b” c"]),
        ("The court: 'the protest is denied'.", ["the protest is denied"]),
        ("‘denied’ and «reasonable»", ["denied", "reasonable"]),
        ("„denied“", ["denied"]),
        ("＂denied＂", ["denied"]),
        ("the agencies' bids were late", []),
    ],
)
def test_quoted_passages_pair_marks_in_order(text: str, passages: list[str]) -> None:
    assert quoted_passages(text) == passages


@pytest.mark.parametrize(
    "text", ['an "unclosed quotation', "a stray ” mark", "« unclosed", "'open"]
)
def test_marks_that_do_not_pair_are_unverifiable(text: str) -> None:
    assert quoted_passages(text) is None


@pytest.mark.parametrize(
    "text",
    [
        'The court said "no" and "the claim is barred"',  # a short quote no longer hides the next
        'He said "the protest "is sustained" today"',  # the inner quotation is checked
        "The tribunal wrote 'the claim is barred'.",  # single quotes are checked
        'Unclosed "the protest is denied',  # cannot be checked: rejected
    ],
)
def test_fabricated_or_unverifiable_quotations_fail(text: str) -> None:
    assert not quotations_hold(text, [SOURCE])


def test_genuine_quotations_and_apostrophes_hold() -> None:
    text = "The agency's view: “protest is denied” and 'evaluation was reasonable'."
    assert quotations_hold(text, [SOURCE])
