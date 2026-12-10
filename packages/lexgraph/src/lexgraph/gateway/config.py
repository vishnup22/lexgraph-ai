"""Centralized model routing: every model call names a role, and the role maps to a route.

Routes are configuration (JSON file named by ``LEXGRAPH_MODEL_ROUTES``), never code. API keys
are referenced by environment variable name and resolved at runtime; they are never stored
in the configuration, logged, or included in errors.
"""

import json
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class ModelRole(StrEnum):
    RESEARCH_PLANNER = "research_planner"
    ASSERTION_EXTRACTOR = "assertion_extractor"
    EVIDENCE_VERIFIER = "evidence_verifier"
    OPPOSING_COUNSEL = "opposing_counsel"
    SYNTHESIZER = "synthesizer"
    ONTOLOGY_EXTRACTOR = "ontology_extractor"


class ModelRoute(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: HttpUrl
    model_id: str = Field(min_length=1)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]*$")
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=4096, ge=1, le=128_000)
    timeout_seconds: float = Field(default=120.0, gt=0, le=900)
    max_attempts: int = Field(default=3, ge=1, le=5)
    supports_json_schema: bool = True


class GatewayConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    routes: dict[ModelRole, ModelRoute]
    invalid_output_retries: int = Field(default=1, ge=0, le=2)

    @model_validator(mode="after")
    def _distinct_verifier(self) -> Self:
        extractor = self.routes.get(ModelRole.ASSERTION_EXTRACTOR)
        verifier = self.routes.get(ModelRole.EVIDENCE_VERIFIER)
        if extractor and verifier and extractor.model_id == verifier.model_id:
            # Independent verification: the verifier must not be the extracting model (§5).
            raise ValueError("evidence_verifier must use a different model than the extractor")
        return self

    @classmethod
    def load(cls, path: Path) -> "GatewayConfig":
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
