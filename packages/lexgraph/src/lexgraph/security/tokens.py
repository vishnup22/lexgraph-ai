"""Access tokens for the MCP endpoint (LEX-005, ADR-0009).

A token stands for one user, on one matter, for a fixed set of read-only tools, until it
expires or is revoked. Only its SHA-256 is stored. Every use re-checks that the user is
active and still a member of the matter, so revoking access to the matter revokes the
token too. Tokens cannot do anything the user could not do in the application.
"""

import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator

from lexgraph.common.errors import AuthenticationError, AuthorizationError
from lexgraph.common.hashing import sha256_text
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import SecurityRepository, _actor, _append, audit

TOKEN_PREFIX = "lgx_"  # noqa: S105 - a public prefix that marks tokens, not a secret
MAX_ACTIVE_TOKENS = 10
_TOOL = re.compile(r"^[a-z][a-z_]{0,39}$")


class NewToken(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    matter_id: uuid.UUID
    tools: frozenset[str] = Field(min_length=1, max_length=10)
    label: str = Field(min_length=1, max_length=100)
    days: int = Field(default=30, ge=1, le=90)

    @field_validator("tools")
    @classmethod
    def _names(cls, value: frozenset[str]) -> frozenset[str]:
        if not all(_TOOL.fullmatch(name) for name in value):
            raise ValueError("invalid tool name")
        return value


class TokenInfo(BaseModel):
    """A token's metadata; never the token itself."""

    model_config = ConfigDict(frozen=True)

    token_id: uuid.UUID
    user_id: uuid.UUID
    matter_id: uuid.UUID
    tools: list[str]
    label: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class TokenGrant:
    """What a presented token allows, re-established on every use."""

    token_id: uuid.UUID
    actor: Actor
    matter_id: uuid.UUID
    tools: frozenset[str]


class TokenStore:
    def __init__(self, database: Database, security: SecurityRepository) -> None:
        self._db = database
        self._security = security

    async def create(self, actor: Actor, request: NewToken) -> tuple[str, TokenInfo]:
        """A new token for the actor on a matter they belong to. Returned once."""
        await self._security.require_matter(actor, request.matter_id, Permission.RUN_WORKFLOW)
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token_id = uuid.uuid4()
        expires = datetime.now(UTC) + timedelta(days=request.days)
        async with self._db.transaction() as conn:
            # Serialize this user's token creations so the limit holds under concurrency.
            await conn.execute(
                "SELECT 1 FROM users WHERE user_id = %s FOR UPDATE", (actor.user_id,)
            )
            active = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM mcp_tokens WHERE user_id = %s"
                    " AND revoked_at IS NULL AND expires_at > now()",
                    (actor.user_id,),
                )
            ).fetchone()
            if active is not None and active["n"] >= MAX_ACTIVE_TOKENS:
                raise AuthorizationError(f"at most {MAX_ACTIVE_TOKENS} active tokens per user")
            row = await (
                await conn.execute(
                    "INSERT INTO mcp_tokens (token_id, token_sha256, tenant_id, user_id,"
                    " matter_id, tools, label, expires_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
                    (
                        token_id,
                        sha256_text(token),
                        actor.tenant_id,
                        actor.user_id,
                        request.matter_id,
                        sorted(request.tools),
                        request.label,
                        expires,
                    ),
                )
            ).fetchone()
            detail = {"matter_id": str(request.matter_id), "tools": sorted(request.tools)}
            await audit(conn, actor, "mcp_token.create", str(token_id), detail)
        return token, TokenInfo.model_validate(row)

    async def listed(self, actor: Actor, *, tenant_wide: bool = False) -> list[TokenInfo]:
        """The actor's tokens; with ``tenant_wide``, an administrator's view of the tenant's
        tokens (so a leaked one can be found and revoked)."""
        if tenant_wide:
            actor.require(Permission.MANAGE_USERS)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT * FROM mcp_tokens WHERE tenant_id = %s"
                    " AND (%s OR user_id = %s) ORDER BY created_at DESC LIMIT 500",
                    (actor.tenant_id, tenant_wide, actor.user_id),
                )
            ).fetchall()
        return [TokenInfo.model_validate(r) for r in rows]

    async def revoke(self, actor: Actor, token_id: uuid.UUID) -> None:
        """Revoke one of the actor's own tokens (an administrator: any in the tenant)."""
        owner_only = "" if actor.can(Permission.MANAGE_USERS) else " AND user_id = %(user)s"
        async with self._db.transaction() as conn:
            result = await conn.execute(
                "UPDATE mcp_tokens SET revoked_at = coalesce(revoked_at, now())"  # noqa: S608 - constant
                " WHERE token_id = %(token)s AND tenant_id = %(tenant)s" + owner_only,
                {"token": token_id, "tenant": actor.tenant_id, "user": actor.user_id},
            )
            if result.rowcount != 1:
                raise AuthorizationError("token not found")
            await audit(conn, actor, "mcp_token.revoke", str(token_id))

    async def record_call(self, grant: TokenGrant, tool: str, outcome: str) -> None:
        """Audit one tool call made with a token."""
        async with self._db.transaction() as conn:
            detail = {"token_id": str(grant.token_id), "outcome": outcome}
            await audit(conn, grant.actor, f"mcp.call.{tool}", str(grant.matter_id), detail)

    async def record_invalid(self) -> None:
        """Audit a request with an unknown, expired or revoked token (no tenant is known)."""
        async with self._db.transaction() as conn:
            await _append(conn, (None, None), "security.denied", "mcp", {"reason": "invalid token"})

    async def resolve(self, token: str) -> TokenGrant:
        """The grant for a presented token. Raises AuthenticationError for an unknown,
        expired or revoked token or an inactive user, AuthorizationError if the user is no
        longer a member of the token's matter."""
        if not token.startswith(TOKEN_PREFIX):
            raise AuthenticationError("invalid token")
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "UPDATE mcp_tokens t SET last_used_at = now() FROM users u"
                    " WHERE t.token_sha256 = %s AND u.user_id = t.user_id"
                    " AND t.revoked_at IS NULL AND t.expires_at > now() AND u.is_active"
                    " AND u.tenant_id = t.tenant_id"
                    " RETURNING t.token_id, t.matter_id, t.tools, u.*",
                    (sha256_text(token),),
                )
            ).fetchone()
        if row is None:
            raise AuthenticationError("invalid, expired or revoked token")
        actor = _actor(row)
        try:  # the permission needed to create the token, on every use
            await self._security.require_matter(actor, row["matter_id"], Permission.RUN_WORKFLOW)
        except AuthorizationError:
            async with self._db.transaction() as conn:
                await audit(
                    conn, actor, "security.denied", "mcp", {"reason": "token not authorized"}
                )
            raise
        return TokenGrant(
            token_id=row["token_id"],
            actor=actor,
            matter_id=row["matter_id"],
            tools=frozenset(row["tools"]),
        )
