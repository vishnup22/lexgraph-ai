"""Service configuration, read from environment variables (contract: ``.env.example``).

Secrets are ``SecretStr``: they never appear in ``repr``, logs or error messages. Optional
integrations (vector index, reranker, graph, model gateway) are enabled only when their
variables are set; the service reports which integrations are active in ``/readyz``.
"""

import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from lexgraph.workflows.model import (
    MAX_RUN_CALLS,
    MAX_RUN_INPUT_TOKENS,
    MAX_RUN_OUTPUT_TOKENS,
    BudgetLimits,
)

DEVELOPMENT_CREDENTIAL = "lexgraph-dev-only"  # compose.yaml; refused in production
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

_ENV = {
    "environment": "LEXGRAPH_ENV",
    "log_level": "LEXGRAPH_LOG_LEVEL",
    "database_url": "LEXGRAPH_DATABASE_URL",
    "model_routes_path": "LEXGRAPH_MODEL_ROUTES",
    "max_classification": "LEXGRAPH_MAX_CLASSIFICATION",
    "max_run_calls": "LEXGRAPH_MAX_RUN_CALLS",
    "max_run_input_tokens": "LEXGRAPH_MAX_RUN_INPUT_TOKENS",
    "max_run_output_tokens": "LEXGRAPH_MAX_RUN_OUTPUT_TOKENS",
    "run_worker": "LEXGRAPH_RUN_WORKER",
    "secure_cookies": "LEXGRAPH_SECURE_COOKIES",
    "neo4j_uri": "LEXGRAPH_NEO4J_URI",
    "neo4j_user": "LEXGRAPH_NEO4J_USER",
    "neo4j_password": "LEXGRAPH_NEO4J_PASSWORD",
    "qdrant_url": "LEXGRAPH_QDRANT_URL",
    "qdrant_api_key": "LEXGRAPH_QDRANT_API_KEY",
    "qdrant_collection": "LEXGRAPH_QDRANT_COLLECTION",
    "embeddings_url": "LEXGRAPH_EMBEDDINGS_URL",
    "embeddings_model": "LEXGRAPH_EMBEDDINGS_MODEL",
    "embeddings_dimensions": "LEXGRAPH_EMBEDDINGS_DIMENSIONS",
    "embeddings_api_key": "LEXGRAPH_EMBEDDINGS_API_KEY",
    "reranker_url": "LEXGRAPH_RERANKER_URL",
    "reranker_model": "LEXGRAPH_RERANKER_MODEL",
    "retrieval_config_path": "LEXGRAPH_RETRIEVAL_CONFIG",
}


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseModel):
    # Validation errors never show the input: it may hold credentials.
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    environment: Environment = Environment.DEVELOPMENT
    log_level: LogLevel = "INFO"
    database_url: SecretStr | None = None
    model_routes_path: Path | None = None
    # Highest DataClassification (0 = PUBLIC) admitted for brief uploads. The shared corpus
    # is always PUBLIC-only, whatever this is set to.
    max_classification: int = Field(default=0, ge=0, le=3)
    # Deployment ceiling for one workflow run's model budget. A request above it is refused;
    # the ceiling itself cannot exceed the hard ceiling in ``lexgraph.workflows.model``.
    max_run_calls: int = Field(default=BudgetLimits().max_calls, ge=1, le=MAX_RUN_CALLS)
    max_run_input_tokens: int = Field(
        default=BudgetLimits().max_input_tokens, ge=1, le=MAX_RUN_INPUT_TOKENS
    )
    max_run_output_tokens: int = Field(
        default=BudgetLimits().max_output_tokens, ge=1, le=MAX_RUN_OUTPUT_TOKENS
    )
    run_worker: bool = False
    secure_cookies: bool = True
    neo4j_uri: str | None = None
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr | None = None
    qdrant_url: str | None = None
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = "lexgraph_paragraphs"
    embeddings_url: str | None = None
    embeddings_model: str | None = None
    embeddings_dimensions: int | None = Field(default=None, ge=8, le=8192)
    embeddings_api_key: SecretStr | None = None
    reranker_url: str | None = None
    reranker_model: str | None = None
    retrieval_config_path: Path | None = None  # JSON retrieval policy (LEX-005)

    @model_validator(mode="after")
    def _production_is_safe(self) -> "Settings":
        """Refuse to start a production service with development settings."""
        if self.environment is not Environment.PRODUCTION:
            return self
        problems = [] if self.secure_cookies else ["LEXGRAPH_SECURE_COOKIES must be true"]
        secrets = {
            "LEXGRAPH_DATABASE_URL": self.database_url,
            "LEXGRAPH_NEO4J_PASSWORD": self.neo4j_password,
            "LEXGRAPH_QDRANT_API_KEY": self.qdrant_api_key,
        }
        problems += [
            f"{name} uses the published development credential"
            for name, value in secrets.items()
            if value is not None and DEVELOPMENT_CREDENTIAL in value.get_secret_value()
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def run_budget_ceiling(self) -> BudgetLimits:
        return BudgetLimits(
            max_calls=self.max_run_calls,
            max_input_tokens=self.max_run_input_tokens,
            max_output_tokens=self.max_run_output_tokens,
        )

    @property
    def dense_enabled(self) -> bool:
        return bool(
            self.qdrant_url
            and self.embeddings_url
            and self.embeddings_model
            and self.embeddings_dimensions
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env
        return cls.model_validate(
            {field: source[var] for field, var in _ENV.items() if source.get(var) not in (None, "")}
        )
