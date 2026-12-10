import pytest
from pydantic import ValidationError

from lexgraph.common.errors import PolicyViolationError
from lexgraph.documents.model import DataClassification as C
from lexgraph.policy.classification import ClassificationPolicy, DataOperation


@pytest.mark.parametrize("operation", list(DataOperation))
def test_export_controlled_is_always_denied(operation: DataOperation) -> None:
    permissive = ClassificationPolicy(
        max_classification=C.PRIVILEGED, max_logged_classification=C.PRIVILEGED
    )
    decision = permissive.evaluate(C.EXPORT_CONTROLLED, operation)
    assert not decision.allowed
    assert "export-controlled" in decision.reason


def test_export_controlled_cannot_be_admitted_by_configuration() -> None:
    with pytest.raises(ValidationError, match="export-controlled"):
        ClassificationPolicy(max_classification=C.EXPORT_CONTROLLED)


def test_logging_limit_cannot_exceed_admission_limit() -> None:
    with pytest.raises(ValidationError, match="logging limit"):
        ClassificationPolicy(max_classification=C.PUBLIC, max_logged_classification=C.INTERNAL)


@pytest.mark.parametrize(
    ("classification", "operation", "allowed"),
    [
        (C.PUBLIC, DataOperation.INGEST, True),
        (C.PUBLIC, DataOperation.LOG_CONTENT, True),
        (C.INTERNAL, DataOperation.INGEST, False),
        (C.CONFIDENTIAL, DataOperation.MODEL_INFERENCE, False),
        (C.PRIVILEGED, DataOperation.TOOL_ACCESS, False),
    ],
)
def test_default_policy_admits_public_only(
    classification: C, operation: DataOperation, allowed: bool
) -> None:
    assert ClassificationPolicy().evaluate(classification, operation).allowed is allowed


def test_content_logging_is_limited_separately() -> None:
    policy = ClassificationPolicy(max_classification=C.CONFIDENTIAL)
    assert policy.evaluate(C.CONFIDENTIAL, DataOperation.INDEX).allowed
    logging = policy.evaluate(C.CONFIDENTIAL, DataOperation.LOG_CONTENT)
    assert not logging.allowed
    assert logging.reason == "CONFIDENTIAL content may not be logged verbatim"


def test_enforce_raises_with_reason() -> None:
    policy = ClassificationPolicy()
    policy.enforce(C.PUBLIC, DataOperation.INGEST)
    with pytest.raises(PolicyViolationError, match="ingest denied: INTERNAL exceeds"):
        policy.enforce(C.INTERNAL, DataOperation.INGEST)
