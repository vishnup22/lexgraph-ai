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

from pydantic import BaseModel, ConfigDict, Field, SecretStr

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

_ENV = {
    "environment": "LEXGRAPH_ENV",
    "log_level": "LEXGRAPH_LOG_LEVEL",
    "database_url": "LEXGRAPH_DATABASE_URL",
    "model_routes_path": "LEXGRAPH_MODEL_ROUTES",
    "max_classification": "LEXGRAPH_MAX_CLASSIFICATION",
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
}


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: Environment = Environment.DEVELOPMENT
    log_level: LogLevel = "INFO"
    database_url: SecretStr | None = None
    model_routes_path: Path | None = None
    max_classification: int = Field(default=0, ge=0, le=3)  # DataClassification; 0 = PUBLIC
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
