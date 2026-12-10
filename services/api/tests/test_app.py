import json
import logging
import sys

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
from lexgraph_api.app import _status_for, create_app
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
    assert "RuntimeError: boom" in line["exception"]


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
