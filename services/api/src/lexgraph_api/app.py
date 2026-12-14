"""FastAPI application factory.

Every endpoint except liveness/readiness and login requires an authenticated session;
authorization (role, tenant, matter membership) is enforced by the core services. Every
request refused for authorization or data-classification policy is written to the tenant's
audit log as ``security.denied``.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from lexgraph.common.errors import (
    ApprovalError,
    AuthenticationError,
    AuthorizationError,
    BudgetExceededError,
    InvalidTransitionError,
    LexGraphError,
    PolicyViolationError,
)
from lexgraph.security.model import Actor
from lexgraph_api import (
    routes_auth,
    routes_context,
    routes_corpus,
    routes_documents,
    routes_matters,
    routes_mcp,
    routes_ontology,
    routes_reviews,
    routes_verification,
    routes_workspace,
)
from lexgraph_api.container import Container, build_container, run_worker
from lexgraph_api.limits import BodyLimitMiddleware
from lexgraph_api.observability import CorrelationIdMiddleware, configure_logging
from lexgraph_api.settings import Environment, Settings

_logger = logging.getLogger("lexgraph.api")
_INTERNAL = 500
ContainerFactory = Callable[[Settings], Awaitable[Container]]


async def _invalid_request(_request: Request, error: Exception) -> Response:
    """What is wrong and where, without FastAPI's echo of the input: that may be privileged,
    and invalid Unicode in it cannot be encoded (it turned the 422 into a 500)."""
    assert isinstance(error, RequestValidationError)  # noqa: S101 - registered for this type
    detail = [{key: e[key] for key in ("type", "loc", "msg")} for e in error.errors()]
    return Response(json.dumps({"detail": detail}), 422, media_type="application/json")


class HealthResponse(BaseModel):
    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    environment: Environment
    checks: dict[str, Literal["ok", "failed", "not_configured"]]


def _status_for(error: LexGraphError) -> int:
    if isinstance(error, AuthenticationError):
        return 401
    if isinstance(error, AuthorizationError):
        return 404 if "not found" in str(error) else 403
    if isinstance(error, InvalidTransitionError | ApprovalError):
        return 409
    if isinstance(error, PolicyViolationError | ValueError):
        return 422
    if isinstance(error, BudgetExceededError):
        return 429
    return _INTERNAL


async def _audit_denial(request: Request, error: LexGraphError) -> None:
    actor = getattr(request.state, "actor", None)
    if isinstance(actor, Actor):
        container: Container = request.app.state.container
        await container.security.record_denial(
            (actor.tenant_id, actor.user_id),
            f"{request.method} {request.url.path}",
            f"{type(error).__name__}: {error}",
        )


async def _readiness(
    container: Container | None,
) -> dict[str, Literal["ok", "failed", "not_configured"]]:
    if container is None:
        return {"database": "failed"}
    checks: dict[str, Literal["ok", "failed", "not_configured"]] = {}
    try:
        checks["database"] = "ok" if await container.database.ping() else "failed"
    except Exception:  # readiness reports failure; details are logged, not returned
        _logger.exception("database readiness check failed")
        checks["database"] = "failed"
    checks["model_gateway"] = "ok" if container.engine else "not_configured"
    checks["graph"] = "ok" if container.graph else "not_configured"
    checks["dense_retrieval"] = "ok" if container.settings.dense_enabled else "not_configured"
    return checks


def create_app(
    settings: Settings | None = None, container_factory: ContainerFactory = build_container
) -> FastAPI:
    config = settings or Settings.from_env()
    configure_logging(config.log_level)
    is_production = config.environment is Environment.PRODUCTION

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = await container_factory(config)
        if config.run_worker and container.engine is not None:
            container.worker = asyncio.create_task(run_worker(container.engine))
        app.state.container = container
        try:
            yield
        finally:
            await container.close()

    app = FastAPI(
        title="LexGraph AI API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CorrelationIdMiddleware)  # last added runs first: 413s carry the id
    for module in (
        routes_auth,
        routes_matters,
        routes_corpus,
        routes_ontology,
        routes_context,
        routes_mcp,
        routes_verification,
        routes_reviews,
        routes_documents,
        routes_workspace,
    ):
        app.include_router(module.router)

    @app.exception_handler(LexGraphError)
    async def lexgraph_error(request: Request, error: LexGraphError) -> JSONResponse:
        if isinstance(error, AuthorizationError | PolicyViolationError):
            await _audit_denial(request, error)
        code = _status_for(error)
        if code == _INTERNAL:
            _logger.error("unhandled domain error: %s", type(error).__name__)
            return JSONResponse({"detail": "internal error"}, status_code=_INTERNAL)
        return JSONResponse({"detail": str(error)}, status_code=code)

    @app.get("/healthz", tags=["operations"])
    async def healthz() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/readyz", tags=["operations"])
    async def readyz(request: Request) -> JSONResponse:
        checks = await _readiness(getattr(request.app.state, "container", None))
        ready = checks.get("database") == "ok"
        body = ReadinessResponse(
            status="ready" if ready else "not_ready", environment=config.environment, checks=checks
        )
        return JSONResponse(body.model_dump(mode="json"), status_code=200 if ready else 503)

    return app
