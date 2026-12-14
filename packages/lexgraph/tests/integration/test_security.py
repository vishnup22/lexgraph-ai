"""Live PostgreSQL tests for authentication, authorization, isolation and audit (WP15)."""

import asyncio
import uuid

import psycopg
import pytest
from pydantic import SecretStr

from lexgraph.common.errors import AuthenticationError, AuthorizationError
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Permission, Role
from lexgraph.security.store import (
    MAX_DENIAL_ROWS,
    MAX_FAILED_LOGINS,
    NewUser,
    SecurityRepository,
)

pytestmark = pytest.mark.anyio
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential


def new_user(tenant: str, email: str, role: Role) -> NewUser:
    return NewUser(
        tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)
    )


async def login(repo: SecurityRepository, email: str) -> Actor:
    return (await repo.login(email, PASSWORD))[1]


@pytest.fixture
async def repo(database: Database) -> SecurityRepository:
    repo = SecurityRepository(database)
    for tenant in ("firm-a", "firm-b"):
        await repo.create_tenant(tenant, tenant)
    await repo.create_user(None, new_user("firm-a", "Admin@A.example", Role.ADMIN))
    await repo.create_user(None, new_user("firm-a", "atty@a.example", Role.ATTORNEY))
    await repo.create_user(None, new_user("firm-a", "para@a.example", Role.PARALEGAL))
    await repo.create_user(None, new_user("firm-b", "atty@b.example", Role.ATTORNEY))
    return repo


async def test_login_session_and_logout(repo: SecurityRepository) -> None:
    token, actor = await repo.login("ADMIN@a.example ", PASSWORD)
    assert actor.role is Role.ADMIN
    assert (await repo.resolve_session(token)) == actor
    await repo.logout(token, actor)
    with pytest.raises(AuthenticationError):
        await repo.resolve_session(token)
    with pytest.raises(AuthenticationError):
        await repo.resolve_session("forged-token")


async def test_failures_lock_the_account_and_messages_do_not_leak(
    repo: SecurityRepository, database: Database
) -> None:
    with pytest.raises(AuthenticationError, match="invalid email or password") as unknown:
        await repo.login("nobody@a.example", PASSWORD)
    for _ in range(MAX_FAILED_LOGINS):
        with pytest.raises(AuthenticationError) as wrong:
            await repo.login("atty@a.example", "wrong password!!")
        assert str(wrong.value) == str(unknown.value)
    # Regression: failure accounting must survive the failing request's rollback.
    with pytest.raises(AuthenticationError):
        await repo.login("atty@a.example", PASSWORD)  # locked, even with the right password
    async with database.transaction() as conn:
        row = await (
            await conn.execute("SELECT locked_until FROM users WHERE email = 'atty@a.example'")
        ).fetchone()
        failures = await (
            await conn.execute(
                "SELECT count(*) AS n FROM audit_log WHERE action = 'session.login_failed'"
            )
        ).fetchone()
    assert row is not None
    assert row["locked_until"] is not None
    assert failures is not None
    assert failures["n"] == MAX_FAILED_LOGINS + 1


async def test_roles_and_tenant_boundaries(repo: SecurityRepository) -> None:
    admin = await login(repo, "admin@a.example")
    paralegal = await login(repo, "para@a.example")
    other = await login(repo, "atty@b.example")
    with pytest.raises(AuthorizationError):
        await repo.create_user(paralegal, new_user("firm-a", "x@a.example", Role.ADMIN))
    with pytest.raises(AuthorizationError, match="another tenant"):
        await repo.create_user(admin, new_user("firm-b", "x@b.example", Role.VIEWER))
    assert not admin.can(Permission.APPROVE_OUTPUT)

    matter = await repo.create_matter(paralegal, "Protest of Example Systems (SYNTHETIC)")
    await repo.require_matter(paralegal, matter, Permission.RUN_WORKFLOW)
    with pytest.raises(AuthorizationError, match="matter not found"):
        await repo.require_matter(other, matter, Permission.VIEW_MATTER)
    attorney = await login(repo, "atty@a.example")
    with pytest.raises(AuthorizationError, match="matter not found"):
        await repo.require_matter(attorney, matter, Permission.VIEW_MATTER)  # not a member
    await repo.add_member(paralegal, matter, attorney.user_id)
    await repo.require_matter(attorney, matter, Permission.APPROVE_OUTPUT)
    with pytest.raises(AuthorizationError, match="not in this tenant"):
        await repo.add_member(paralegal, matter, other.user_id)
    assert [m["matter_id"] for m in await repo.matters_for(attorney)] == [matter]
    assert await repo.matters_for(other) == []
    with pytest.raises(AuthorizationError):
        await repo.require_matter(attorney, uuid.uuid4(), Permission.VIEW_MATTER)


async def test_audit_log_is_append_only(repo: SecurityRepository, database: Database) -> None:
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(psycopg.errors.IntegrityConstraintViolation):
            async with database.transaction() as conn:
                await conn.execute(statement)


async def _audit_rows(database: Database, action: str) -> list[dict[str, object]]:
    async with database.transaction() as conn:
        rows = await (
            await conn.execute(
                "SELECT tenant_id, actor_id, target, detail FROM audit_log WHERE action = %s"
                " ORDER BY audit_id",
                (action,),
            )
        ).fetchall()
    return [dict(r) for r in rows]


async def test_actorless_events_are_visible_to_their_tenant(
    repo: SecurityRepository, database: Database
) -> None:
    """LEX-001 F15: failed logins and bootstrap actions used to be logged with no tenant, so
    the tenant's audit view (filtered by tenant) never showed them."""
    with pytest.raises(AuthenticationError):
        await repo.login("atty@b.example", "wrong password!!")
    (failed,) = await _audit_rows(database, "session.login_failed")
    assert failed["tenant_id"] == "firm-b"
    assert failed["actor_id"] is None  # the attempt is not attributed to the account owner
    created = await _audit_rows(database, "user.create")
    assert [r["tenant_id"] for r in created] == ["firm-a", "firm-a", "firm-a", "firm-b"]
    tenants = await _audit_rows(database, "tenant.create")
    assert [r["tenant_id"] for r in tenants] == ["firm-a", "firm-b"]


async def test_denials_are_recorded_and_run_rights_rechecked(
    repo: SecurityRepository, database: Database
) -> None:
    attorney = await login(repo, "atty@a.example")
    viewer_id = await repo.create_user(None, new_user("firm-a", "view@a.example", Role.VIEWER))
    matter = await repo.create_matter(attorney, "Synthetic matter")
    await repo.add_member(attorney, matter, viewer_id)
    assert await repo.may_run(attorney.user_id, "firm-a", matter)
    assert not await repo.may_run(attorney.user_id, "firm-b", matter)  # wrong tenant
    assert not await repo.may_run(viewer_id, "firm-a", matter)  # role cannot run workflows
    assert not await repo.may_run(uuid.uuid4(), "firm-a", matter)  # unknown user
    async with database.transaction() as conn:
        await conn.execute(
            "UPDATE users SET is_active = false WHERE user_id = %s", (attorney.user_id,)
        )
    assert not await repo.may_run(attorney.user_id, "firm-a", matter)  # deactivated

    await repo.record_denial(("firm-a", attorney.user_id), "GET /api/x", "AuthorizationError: no")
    (denied,) = await _audit_rows(database, "security.denied")
    assert denied == {
        "tenant_id": "firm-a",
        "actor_id": attorney.user_id,
        "target": "GET /api/x",
        "detail": {"reason": "AuthorizationError: no"},
    }


async def test_a_flood_of_refusals_is_counted_not_itemized(
    repo: SecurityRepository, database: Database
) -> None:
    """LEX-012: a caller cannot flood the audit log, and no refusal goes uncounted. Refusals
    run concurrently, so the count must be atomic."""
    attorney = await login(repo, "atty@a.example")
    other = uuid.uuid4()
    total = MAX_DENIAL_ROWS + 25
    who = ("firm-a", attorney.user_id)
    await asyncio.gather(*(repo.record_denial(who, f"GET /{n}", "no") for n in range(total)))
    await repo.record_denial(("firm-a", other), "GET /other", "no")  # its own allowance
    itemized = await _audit_rows(database, "security.denied")
    marks = await _audit_rows(database, "security.denials_limited")
    async with database.transaction() as conn:
        row = await (
            await conn.execute(
                "SELECT sum(denials)::int AS n, count(*)::int AS windows FROM denial_windows"
                " WHERE actor_id = %s",
                (attorney.user_id,),
            )
        ).fetchone()
    assert row is not None
    assert row["n"] == total  # every refusal is counted
    assert other in [r["actor_id"] for r in itemized]
    if row["windows"] == 1:  # the flood did not straddle a minute boundary
        assert len(itemized) == MAX_DENIAL_ROWS + 1
        assert len(marks) == 1
        (limited,) = await repo.limited_denials("firm-a")
        assert (limited["denials"], limited["not_itemized"]) == (total, 25)
        assert await repo.limited_denials("firm-b") == []
