"""Authentication and administration endpoints."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from lexgraph.common.errors import AuthenticationError
from lexgraph.security.model import Actor, Permission, Role
from lexgraph.security.store import SESSION_LIFETIME, NewUser
from lexgraph_api.deps import (
    CSRF_HEADER,
    SESSION_COOKIE,
    ActorDep,
    ContainerDep,
    RateLimiter,
    client_key,
    session_token,
)

router = APIRouter(prefix="/api", tags=["auth"])
_login_limiter = RateLimiter(capacity=10, per_second=10 / 300)  # 10 attempts per 5 minutes


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: SecretStr


class ActorView(BaseModel):
    user_id: uuid.UUID
    tenant_id: str
    role: Role
    email: str
    permissions: list[Permission]


def view(actor: Actor) -> ActorView:
    return ActorView(
        user_id=actor.user_id,
        tenant_id=actor.tenant_id,
        role=actor.role,
        email=actor.email,
        permissions=[p for p in Permission if actor.can(p)],
    )


@router.post("/auth/login")
async def login(
    body: LoginRequest, request: Request, response: Response, services: ContainerDep
) -> ActorView:
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing CSRF header")
    for key in (f"ip:{client_key(request)}", f"email:{body.email.strip().lower()}"):
        if not _login_limiter.allow(key):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many login attempts")
    try:
        token, actor = await services.security.login(body.email, body.password.get_secret_value())
    except AuthenticationError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=services.settings.secure_cookies,
        samesite="strict",
        path="/",
    )
    return view(actor)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    actor: ActorDep,
    services: ContainerDep,
    token: Annotated[str, Depends(session_token)],
) -> None:
    await services.security.logout(token, actor)
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/auth/me")
async def me(actor: ActorDep) -> ActorView:
    return view(actor)


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    name: str
    role: Role
    password: SecretStr


@router.post("/admin/users", status_code=status.HTTP_201_CREATED, tags=["admin"])
async def create_user(
    body: CreateUserRequest, actor: ActorDep, services: ContainerDep
) -> dict[str, uuid.UUID]:
    user = NewUser(
        tenant_id=actor.tenant_id,
        email=body.email,
        name=body.name,
        role=body.role,
        password=body.password,
    )
    return {"user_id": await services.security.create_user(actor, user)}


class AuditEntry(BaseModel):
    audit_id: int
    actor_id: uuid.UUID | None
    action: str
    target: str
    detail: dict[str, Any]
    correlation_id: str | None
    created_at: datetime


class LimitedDenials(BaseModel):
    actor_id: uuid.UUID | None
    window_start: datetime
    denials: int
    not_itemized: int


@router.get("/admin/audit/limited-denials", tags=["admin"])
async def limited_denials(actor: ActorDep, services: ContainerDep) -> list[LimitedDenials]:
    """Minutes in which an actor's refusals were counted instead of itemized."""
    actor.require(Permission.VIEW_AUDIT)
    rows = await services.security.limited_denials(actor.tenant_id)
    return [LimitedDenials.model_validate(r) for r in rows]


@router.get("/admin/audit", tags=["admin"])
async def audit_log(
    actor: ActorDep,
    services: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before: Annotated[int | None, Query(ge=1)] = None,
    action: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
) -> list[AuditEntry]:
    """The tenant's records, newest first; ``before`` an id gives the next page."""
    actor.require(Permission.VIEW_AUDIT)
    async with services.database.transaction() as conn:
        rows = await (
            await conn.execute(
                "SELECT audit_id, actor_id, action, target, detail, correlation_id, created_at"
                " FROM audit_log WHERE tenant_id = %s"
                " AND (%s::bigint IS NULL OR audit_id < %s) AND (%s::text IS NULL OR action = %s)"
                " ORDER BY audit_id DESC LIMIT %s",
                (actor.tenant_id, before, before, action, action, limit),
            )
        ).fetchall()
    return [AuditEntry.model_validate(dict(r)) for r in rows]
