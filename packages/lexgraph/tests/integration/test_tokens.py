"""Live PostgreSQL tests for MCP access tokens (LEX-005)."""

import asyncio
import uuid
from dataclasses import dataclass

import pytest
from pydantic import SecretStr, ValidationError

from lexgraph.common.errors import AuthenticationError, AuthorizationError
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import MAX_DENIAL_ROWS, NewUser, SecurityRepository
from lexgraph.security.tokens import MAX_ACTIVE_TOKENS, NewToken, TokenStore

pytestmark = pytest.mark.anyio
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential


async def _user(security: SecurityRepository, tenant: str, email: str, role: Role) -> Actor:
    await security.create_user(
        None,
        NewUser(tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)),
    )
    return (await security.login(email, PASSWORD))[1]


async def _itemized(database: Database, user_id: uuid.UUID) -> int:
    async with database.transaction() as conn:
        row = await (
            await conn.execute(
                "SELECT count(*)::int AS n FROM audit_log"
                " WHERE action = 'security.denied' AND actor_id = %s",
                (user_id,),
            )
        ).fetchone()
    return int(row["n"]) if row else 0


async def _counted(database: Database, user_id: uuid.UUID) -> int:
    async with database.transaction() as conn:
        row = await (
            await conn.execute(
                "SELECT sum(denials)::int AS n FROM denial_windows WHERE actor_id = %s", (user_id,)
            )
        ).fetchone()
    return int(row["n"]) if row else 0


@dataclass
class World:
    tokens: TokenStore
    attorney: Actor
    other: Actor
    viewer: Actor
    admin: Actor
    matter: uuid.UUID
    request: NewToken


@pytest.fixture
async def world(database: Database) -> World:
    security = SecurityRepository(database)
    await security.create_tenant("firm-a", "A")
    attorney = await _user(security, "firm-a", "atty@a.example", Role.ATTORNEY)
    other = await _user(security, "firm-a", "other@a.example", Role.ATTORNEY)
    viewer = await _user(security, "firm-a", "view@a.example", Role.VIEWER)
    admin = await _user(security, "firm-a", "admin@a.example", Role.ADMIN)
    matter = await security.create_matter(attorney, "Matter")
    await security.add_member(attorney, matter, viewer.user_id)
    request = NewToken(matter_id=matter, tools=frozenset({"search"}), label="t")
    return World(TokenStore(database, security), attorney, other, viewer, admin, matter, request)


async def test_tokens_are_scoped_and_rechecked_on_every_use(
    database: Database, world: World
) -> None:
    tokens, attorney, other, viewer = world.tokens, world.attorney, world.other, world.viewer
    matter, request = world.matter, world.request

    token, info = await tokens.create(attorney, request)
    grant = await tokens.resolve(token)
    assert (grant.actor.user_id, grant.matter_id, grant.tools) == (
        attorney.user_id,
        matter,
        frozenset({"search"}),
    )
    assert info.expires_at > info.created_at
    with pytest.raises(AuthenticationError):
        await tokens.resolve("not-a-token")
    with pytest.raises(AuthenticationError):
        await tokens.resolve(token + "x")
    with pytest.raises(AuthorizationError):  # viewers cannot mint credentials
        await tokens.create(viewer, request)
    with pytest.raises(AuthorizationError, match="not found"):  # not a member
        await tokens.create(other, request)
    with pytest.raises(AuthorizationError, match="not found"):  # someone else's token
        await tokens.revoke(other, info.token_id)

    # Every use re-checks: leaving the matter, deactivation and expiry all stop the token.
    async with database.transaction() as conn:
        await conn.execute(
            "DELETE FROM matter_members WHERE matter_id = %s AND user_id = %s",
            (matter, attorney.user_id),
        )
    with pytest.raises(AuthorizationError):
        await tokens.resolve(token)
    async with database.transaction() as conn:  # review regression: the refusal is audited
        denied = await (
            await conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE action = 'security.denied'"
                " AND actor_id = %s AND detail->>'reason' = 'token not authorized'",
                (attorney.user_id,),
            )
        ).fetchone()
    assert denied is not None
    assert denied["n"] == 1
    for _ in range(MAX_DENIAL_ROWS + 4):  # LEX-012 review: these were itemized without limit
        with pytest.raises(AuthorizationError):
            await tokens.resolve(token)
    assert await _itemized(database, attorney.user_id) <= 2 * MAX_DENIAL_ROWS  # two minutes
    assert await _counted(database, attorney.user_id) == MAX_DENIAL_ROWS + 5
    async with database.transaction() as conn:
        await conn.execute(
            "INSERT INTO matter_members (matter_id, user_id) VALUES (%s, %s)",
            (matter, attorney.user_id),
        )
        await conn.execute(
            "UPDATE users SET role = 'viewer' WHERE user_id = %s", (attorney.user_id,)
        )
    with pytest.raises(AuthorizationError):  # review regression: demotion stops the token
        await tokens.resolve(token)
    async with database.transaction() as conn:
        await conn.execute(
            "UPDATE users SET role = 'attorney' WHERE user_id = %s", (attorney.user_id,)
        )
        await conn.execute(
            "UPDATE users SET is_active = false WHERE user_id = %s", (attorney.user_id,)
        )
    with pytest.raises(AuthenticationError):
        await tokens.resolve(token)
    async with database.transaction() as conn:
        await conn.execute(
            "UPDATE users SET is_active = true WHERE user_id = %s", (attorney.user_id,)
        )
        await conn.execute(
            "UPDATE mcp_tokens SET created_at = now() - interval '2 days',"
            " expires_at = now() - interval '1 day' WHERE token_id = %s",
            (info.token_id,),
        )
    with pytest.raises(AuthenticationError):
        await tokens.resolve(token)


async def test_revocation_listing_and_the_active_token_limit(world: World) -> None:
    tokens, attorney, admin, request = world.tokens, world.attorney, world.admin, world.request
    # An administrator may revoke any token in the tenant; at most N active tokens per user.
    second, second_info = await tokens.create(attorney, request)
    await tokens.revoke(admin, second_info.token_id)
    with pytest.raises(AuthenticationError):
        await tokens.resolve(second)
    for _ in range(MAX_ACTIVE_TOKENS - 1):
        await tokens.create(attorney, request)
    # Review regression: concurrent creations cannot exceed the limit (one slot is left).
    results = await asyncio.gather(
        *(tokens.create(attorney, request) for _ in range(5)), return_exceptions=True
    )
    assert sum(not isinstance(r, BaseException) for r in results) == 1
    assert all(isinstance(r, AuthorizationError) for r in results if isinstance(r, BaseException))
    assert len(await tokens.listed(attorney)) == MAX_ACTIVE_TOKENS + 1
    assert len(await tokens.listed(admin, tenant_wide=True)) == MAX_ACTIVE_TOKENS + 1
    with pytest.raises(AuthorizationError):
        await tokens.listed(attorney, tenant_wide=True)


def test_token_requests_are_validated() -> None:
    with pytest.raises(ValidationError):
        NewToken(matter_id=uuid.uuid4(), tools=frozenset({"Search!"}), label="t")
    with pytest.raises(ValidationError):
        NewToken(matter_id=uuid.uuid4(), tools=frozenset({"search"}), label="t", days=365)
