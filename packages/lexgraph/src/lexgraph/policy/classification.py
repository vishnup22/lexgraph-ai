"""Data-classification policy: which classifications may flow into which operations.

Rules, in order:
  1. EXPORT_CONTROLLED data is denied for every operation. This cannot be configured away.
  2. Data above ``max_classification`` is denied for every operation.
  3. Verbatim content logging is limited to ``max_logged_classification``.
The Release A demonstration default admits PUBLIC data only.
"""

from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from lexgraph.common.errors import PolicyViolationError
from lexgraph.documents.model import DataClassification


class DataOperation(StrEnum):
    INGEST = "ingest"
    INDEX = "index"
    LOG_CONTENT = "log_content"
    MODEL_INFERENCE = "model_inference"
    TOOL_ACCESS = "tool_access"


class PolicyDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool
    reason: str


class ClassificationPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_classification: DataClassification = DataClassification.PUBLIC
    max_logged_classification: DataClassification = DataClassification.PUBLIC

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.max_classification is DataClassification.EXPORT_CONTROLLED:
            raise ValueError("export-controlled data can never be admitted")
        if self.max_logged_classification > self.max_classification:
            raise ValueError("logging limit cannot exceed the admitted classification")
        return self

    def evaluate(
        self, classification: DataClassification, operation: DataOperation
    ) -> PolicyDecision:
        if classification is DataClassification.EXPORT_CONTROLLED:
            return PolicyDecision(allowed=False, reason="export-controlled data is always blocked")
        if classification > self.max_classification:
            return PolicyDecision(
                allowed=False,
                reason=f"{classification.name} exceeds admitted {self.max_classification.name}",
            )
        if (
            operation is DataOperation.LOG_CONTENT
            and classification > self.max_logged_classification
        ):
            return PolicyDecision(
                allowed=False,
                reason=f"{classification.name} content may not be logged verbatim",
            )
        return PolicyDecision(allowed=True, reason="within policy")

    def enforce(self, classification: DataClassification, operation: DataOperation) -> None:
        decision = self.evaluate(classification, operation)
        if not decision.allowed:
            raise PolicyViolationError(f"{operation.value} denied: {decision.reason}")
