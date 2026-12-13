"""Review request validation and review-target hashing (LEX-008). Pure functions."""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from lexgraph.common.hashing import sha256_json
from lexgraph.workflows.reviews import (
    MAX_LABEL_CHARS,
    ReviewAction,
    ReviewRequest,
    TargetType,
    review_targets,
)


def test_review_requests_are_validated() -> None:
    base: dict[str, Any] = {
        "matter_id": uuid.uuid4(),
        "run_id": uuid.uuid4(),
        "target_type": TargetType.EVIDENCE,
        "target_id": "doc:1:p1",
        "target_sha256": "a" * 64,
        "action": ReviewAction.APPROVE,
        "comment": "ok",
    }
    ReviewRequest(**base)
    for change in (
        {"run_id": None},  # run targets need their run
        {"target_type": TargetType.CONTEXT_ITEM},  # matter items have none
        {"comment": "   "},
        {"comment": "a\x00b"},  # PostgreSQL text cannot store NUL
        {"action": ReviewAction.REQUEST_REVISION},  # evidence is not revised
        {"target_sha256": "A" * 64},
        {"extra": 1},
    ):
        with pytest.raises(ValidationError):
            ReviewRequest(**(base | change))


def _quote(evidence_id: str, quote: str) -> dict[str, Any]:
    return {"evidence_id": evidence_id, "quote": quote, "passed": True}


def test_targets_bind_each_assertion_and_each_cited_passage() -> None:
    first = {
        "text": "x" * 500,
        "support": [_quote("e1", "a"), _quote("e2", "b")],
        "verifier_quotes": [_quote("e1", "a")],  # the same quotation twice counts once
    }
    second = {"text": "", "support": [_quote("e1", "c"), {"quote": "no id"}]}
    report = {"assertions": [first, "not an assertion", second]}
    targets = review_targets(report)
    assert [(t.target_type, t.target_id) for t in targets] == [
        (TargetType.REPORT, "report"),
        (TargetType.ASSERTION, "assertions/0"),
        (TargetType.ASSERTION, "assertions/2"),  # indexes stay those of the report
        (TargetType.EVIDENCE, "e1"),
        (TargetType.EVIDENCE, "e2"),
    ]
    assert targets[0].sha256 == sha256_json(report)
    assert len(targets[1].label) == MAX_LABEL_CHARS
    assert targets[2].label == "Assertion 3"
    # A passage's hash covers every quotation taken from it, in any order.
    swapped = {"assertions": [second, "x", first]}
    e1 = {t.target_id: t.sha256 for t in review_targets(swapped)}["e1"]
    assert e1 == targets[3].sha256
    changed = {"assertions": [first, "x", {**second, "support": [_quote("e1", "d")]}]}
    assert {t.target_id: t.sha256 for t in review_targets(changed)}["e1"] != e1


def test_a_report_without_assertions_is_one_target() -> None:
    assert [t.target_id for t in review_targets({"status": "supported"})] == ["report"]
