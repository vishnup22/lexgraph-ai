import argparse
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from lexgraph.common.errors import (
    ApprovalError,
    AuthenticationError,
    AuthorizationError,
    BudgetExceededError,
    InvalidTransitionError,
    LexGraphError,
    PolicyViolationError,
)
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph_api import cli
from lexgraph_api.app import _status_for, create_app
from lexgraph_api.container import Container, _config
from lexgraph_api.deps import RateLimiter
from lexgraph_api.observability import CORRELATION_HEADER, JsonFormatter, correlation_id_var
from lexgraph_api.settings import Environment, Settings


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(environment=Environment.TEST)))


def test_liveness(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_without_services_is_not_ready(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "environment": "test",
        "checks": {"database": "failed"},
    }


def test_correlation_id_is_generated(client: TestClient) -> None:
    first = client.get("/healthz").headers[CORRELATION_HEADER]
    second = client.get("/healthz").headers[CORRELATION_HEADER]
    assert len(first) == 32
    assert first != second


def test_wellformed_inbound_correlation_id_is_echoed(client: TestClient) -> None:
    response = client.get("/healthz", headers={CORRELATION_HEADER: "req-12345678"})
    assert response.headers[CORRELATION_HEADER] == "req-12345678"


@pytest.mark.parametrize("bad", ["short", "x" * 65, "has space 123", "injecté-12345"])
def test_malformed_inbound_correlation_id_is_replaced(client: TestClient, bad: str) -> None:
    response = client.get("/healthz", headers={CORRELATION_HEADER: bad.encode("utf-8")})
    assert response.headers[CORRELATION_HEADER] != bad
    assert len(response.headers[CORRELATION_HEADER]) == 32


def test_errors_also_carry_correlation_id(client: TestClient) -> None:
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert CORRELATION_HEADER in response.headers


def test_request_log_is_structured(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="lexgraph.api"):
        response = client.get("/healthz", headers={CORRELATION_HEADER: "req-abcdefgh"})
    record = next(r for r in caplog.records if r.getMessage() == "request completed")
    line = json.loads(JsonFormatter().format(record))
    assert response.status_code == 200
    assert line["path"] == "/healthz"
    assert line["status"] == 200
    assert line["method"] == "GET"
    assert isinstance(line["duration_ms"], float)


def test_formatter_includes_context_and_exceptions() -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed %s", ("x",), exc_info)
    token = correlation_id_var.set("ctx-12345678")
    try:
        line = json.loads(JsonFormatter().format(record))
    finally:
        correlation_id_var.reset(token)
    assert line["message"] == "failed x"
    assert line["correlation_id"] == "ctx-12345678"
    # LEX-012: type and stack only; the message may quote privileged text.
    assert "builtins.RuntimeError" in line["exception"]


def test_production_hides_interactive_docs() -> None:
    production = TestClient(create_app(Settings(environment=Environment.PRODUCTION)))
    assert production.get("/docs").status_code == 404
    assert production.get("/openapi.json").status_code == 404
    development = TestClient(create_app(Settings(environment=Environment.DEVELOPMENT)))
    assert development.get("/openapi.json").status_code == 200


class TestSettings:
    def test_defaults(self) -> None:
        settings = Settings.from_env({})
        assert settings.environment is Environment.DEVELOPMENT
        assert settings.log_level == "INFO"

    def test_reads_environment(self) -> None:
        settings = Settings.from_env({"LEXGRAPH_ENV": "production", "LEXGRAPH_LOG_LEVEL": "ERROR"})
        assert (settings.environment, settings.log_level) == (Environment.PRODUCTION, "ERROR")

    @pytest.mark.parametrize("env", [{"LEXGRAPH_ENV": "staging"}, {"LEXGRAPH_LOG_LEVEL": "TRACE"}])
    def test_rejects_invalid_values(self, env: dict[str, str]) -> None:
        with pytest.raises(ValidationError):
            Settings.from_env(env)

    def test_ignores_unrelated_variables(self) -> None:
        assert Settings.from_env({"UNRELATED": "x"}) == Settings()


class TestRateLimiter:
    def test_capacity_refill_and_key_eviction(self) -> None:
        limiter = RateLimiter(capacity=2, per_second=1.0, max_keys=2)
        assert [limiter.allow("a", now=0.0) for _ in range(3)] == [True, True, False]
        assert limiter.allow("a", now=1.0)  # one token refilled
        assert limiter.allow("b", now=1.0)
        assert limiter.allow("c", now=1.0)  # evicts the least recently used key ("a")
        assert [limiter.allow("a", now=1.0) for _ in range(3)] == [True, True, False]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (AuthenticationError("x"), 401),
        (AuthorizationError("run not found"), 404),
        (AuthorizationError("forbidden"), 403),
        (InvalidTransitionError("x"), 409),
        (ApprovalError("x"), 409),
        (PolicyViolationError("x"), 422),
        (BudgetExceededError("x"), 429),
        (LexGraphError("x"), 500),
    ],
)
def test_domain_errors_map_to_http_status(error: LexGraphError, code: int) -> None:
    assert _status_for(error) == code


def test_retrieval_policy_file_overrides_and_is_validated(tmp_path: Path) -> None:
    """LEX-005: switching retrieval policy is a configuration change, validated at startup."""
    backends = RetrievalBackends(PostgresRetrieval(None))  # type: ignore[arg-type]
    assert _config(backends, None).dense is False  # defaults follow the backends
    policy = tmp_path / "retrieval.json"
    policy.write_text('{"final_k": 12, "method_weights": {"lexical": 2}}', encoding="utf-8")
    config = _config(backends, policy)
    assert (config.final_k, config.method_weights) == (12, {"lexical": 2.0})
    policy.write_text('{"dense": true}', encoding="utf-8")  # no vector backend: refused
    with pytest.raises(ValueError, match="no backend"):
        RetrievalPipeline(backends, _config(backends, policy))
    policy.write_text('{"cited_authority": true}', encoding="utf-8")  # PostgreSQL only
    assert RetrievalPipeline(backends, _config(backends, policy))
    for bad, message in [
        ('{"final_k": 0}', "greater than or equal"),
        ('{"unknown": 1}', "Extra inputs"),
        ("[1]", "JSON object"),
    ]:
        policy.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            _config(backends, policy)


def test_example_retrieval_policy_is_valid() -> None:
    example = Path(__file__).resolve().parents[3] / "docs" / "retrieval-policy.example.json"
    config = _config(RetrievalBackends(PostgresRetrieval(None)), example)  # type: ignore[arg-type]
    assert config.ontology_hop is True


def test_exceptions_are_logged_without_their_messages() -> None:
    """LEX-012 regression: driver errors quote the text they failed on, so document content
    reached the server log."""
    quoted = " ".join(["privileged", "words"])  # so the source line does not contain it
    try:
        try:
            raise ValueError(quoted)
        except ValueError as inner:
            raise RuntimeError(quoted) from inner
    except RuntimeError:
        record = logging.LogRecord("x", logging.ERROR, "f", 1, "failed", None, sys.exc_info())
    logged = JsonFormatter().format(record)
    assert quoted not in logged
    assert "builtins.RuntimeError" in logged
    assert "caused by builtins.ValueError" in logged


def test_uvicorn_logs_go_through_the_json_formatter_without_query_strings() -> None:
    uvicorn_error, access = logging.getLogger("uvicorn.error"), logging.getLogger("uvicorn.access")
    uvicorn_error.addHandler(logging.StreamHandler())
    access.addHandler(logging.StreamHandler())
    create_app(Settings(environment=Environment.TEST))
    assert uvicorn_error.handlers == []
    assert uvicorn_error.propagate
    assert access.handlers == []
    assert not access.propagate


@pytest.mark.parametrize(
    ("setting", "variable"),
    [
        ({"secure_cookies": False}, "LEXGRAPH_SECURE_COOKIES"),
        (
            {"database_url": "postgresql://lexgraph:lexgraph-dev-only@db/lexgraph"},
            "LEXGRAPH_DATABASE_URL",
        ),
        ({"neo4j_password": "lexgraph-dev-only"}, "LEXGRAPH_NEO4J_PASSWORD"),
        ({"qdrant_api_key": "lexgraph-dev-only"}, "LEXGRAPH_QDRANT_API_KEY"),
    ],
)
def test_production_refuses_development_settings(setting: dict[str, object], variable: str) -> None:
    assert Settings.model_validate(setting)  # allowed in development
    with pytest.raises(ValidationError, match=variable) as refused:
        Settings.model_validate({"environment": "production", **setting})
    assert "postgresql://" not in str(refused.value)


@pytest.mark.anyio
async def test_the_standalone_worker_logs_through_the_json_formatter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LEX-012 regression: only the API installed the formatter, so the worker's tracebacks
    reached the log with their messages."""
    formatters: list[object] = []

    async def stopped(_engine: object) -> None:
        formatters.extend(h.formatter for h in logging.getLogger().handlers)

    monkeypatch.setattr(cli, "run_worker", stopped)
    monkeypatch.setattr(logging.getLogger(), "handlers", [logging.StreamHandler()])
    container = SimpleNamespace(engine=object(), settings=Settings())
    await cli._worker(argparse.Namespace(), cast(Container, container))
    assert [type(f) for f in formatters] == [JsonFormatter]
