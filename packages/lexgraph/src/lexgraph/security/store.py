"""Users, sessions, matters and audit records in PostgreSQL.

* Session tokens are random 256-bit values; only their SHA-256 is stored.
* Login failures are counted; after ``MAX_FAILED_LOGINS`` the account locks for
  ``LOCKOUT``. Error messages never reveal whether the email exists.
* Every matter read or write goes through :meth:`require_matter`, which enforces tenant
  isolation and matter membership server-side.
* Audit records are written in the same transaction as the action they describe. Events
  with no authenticated actor (failed logins, bootstrap actions) still carry the tenant, so
  the tenant's auditors see them. Refused requests are recorded in their own transaction
  (``record_denial``), because the refused request itself is rolled back.
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from lexgraph.common.context import correlation_id_var
from lexgraph.common.errors import AuthenticationError, AuthorizationError
from lexgraph.common.hashing import sha256_text
from lexgraph.persistence.database import Connection, Database
from lexgraph.security.model import Actor, Permission, Role
from lexgraph.security.passwords import dummy_hash, hash_password, verify_password

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
SESSION_LIFETIME = timedelta(hours=8)
MAX_DENIAL_ROWS = 30  # audit records of refused requests, per actor and minute
_INVALID = "invalid email or password"


async def _append(
    conn: Connection,
    who: tuple[str | None, uuid.UUID | None],
    action: str,
    target: str,
    detail: dict[str, Any] | None,
) -> None:
    """Append one audit record (tenant, actor) in the caller's transaction."""
    await conn.execute(
        "INSERT INTO audit_log (tenant_id, actor_id, action, target, detail, correlation_id)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (*who, action, target, Jsonb(detail or {}), correlation_id_var.get()),
    )


async def audit(
    conn: Connection,
    actor: Actor | None,
    action: str,
    target: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append an audit record in the caller's transaction, tagged with the correlation id."""
    who = (actor.tenant_id, actor.user_id) if actor else (None, None)
    await _append(conn, who, action, target, detail)


async def append_denial(
    conn: Connection,
    who: tuple[str | None, uuid.UUID | None],
    target: str,
    detail: dict[str, Any],
) -> None:
    """Audit a refused request. Beyond ``MAX_DENIAL_ROWS`` per actor and minute, refusals are
    only counted (``denial_windows``), so a caller cannot flood the log; one
    ``security.denials_limited`` record marks the point and no refusal goes uncounted."""
    row = await (
        await conn.execute(
            "INSERT INTO denial_windows (tenant_id, actor_id, window_start, denials)"
            " VALUES (%s, %s, date_trunc('minute', now()), 1)"
            " ON CONFLICT (tenant_id, actor_id, window_start)"
            " DO UPDATE SET denials = denial_windows.denials + 1 RETURNING denials",
            who,
        )
    ).fetchone()
    count = row["denials"] if row else 1
    if count <= MAX_DENIAL_ROWS:
        await _append(conn, who, "security.denied", target, detail)
    elif count == MAX_DENIAL_ROWS + 1:
        limit = {"recorded_per_minute": MAX_DENIAL_ROWS, "further_denials": "counted only"}
        await _append(conn, who, "security.denials_limited", target, limit)


async def tenant_audit(
    conn: Connection, tenant_id: str, action: str, target: str, detail: dict[str, Any]
) -> None:
    """An event with no authenticated actor, attributed to the tenant it concerns."""
    await _append(conn, (tenant_id, None), action, target, detail)


class NewUser(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    name: str = Field(min_length=1, max_length=200)
    role: Role
    password: SecretStr

    @field_validator("email")
    @classmethod
    def _lower(cls, value: str) -> str:
        return value.strip().lower()


class SecurityRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def create_tenant(self, tenant_id: str, name: str) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO tenants (tenant_id, name) VALUES (%s, %s)", (tenant_id, name)
            )
            await tenant_audit(conn, tenant_id, "tenant.create", tenant_id, {})

    async def create_user(self, admin: Actor | None, user: NewUser) -> uuid.UUID:
        """Create a user. ``admin`` None is the bootstrap path used only by the admin CLI."""
        if admin is not None:
            admin.require(Permission.MANAGE_USERS)
            if admin.tenant_id != user.tenant_id:
                raise AuthorizationError("cannot create users in another tenant")
        user_id = uuid.uuid4()
        password_hash = hash_password(user.password.get_secret_value())
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO users (user_id, tenant_id, email, display_name, password_hash, role)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (user_id, user.tenant_id, user.email, user.name, password_hash, user.role),
            )
            detail = {"role": user.role.value, "tenant_id": user.tenant_id}
            who = (user.tenant_id, admin.user_id if admin else None)  # same tenant when admin
            await _append(conn, who, "user.create", str(user_id), detail)
        return user_id

    async def login(self, email: str, password: str) -> tuple[str, Actor]:
        """Verify credentials; return a new session token (shown once) and the actor.

        A failed attempt is committed *before* the error is raised, so failure counting and
        lockout cannot be undone by the rollback of the failing request."""
        async with self._db.transaction() as conn:
            outcome = await self._login(conn, email.strip().lower(), password)
        if outcome is None:
            raise AuthenticationError(_INVALID)
        return outcome

    async def _login(self, conn: Connection, email: str, password: str) -> tuple[str, Actor] | None:
        now = datetime.now(UTC)
        row = await (
            await conn.execute("SELECT * FROM users WHERE email = %s FOR UPDATE", (email,))
        ).fetchone()
        if row is None:
            verify_password(password, dummy_hash())
            return None
        locked = row["locked_until"] is not None and row["locked_until"] > now
        if not row["is_active"] or locked or not verify_password(password, row["password_hash"]):
            await self._record_failure(conn, row, now, locked=locked)
            return None
        await conn.execute(
            "UPDATE users SET failed_logins = 0, locked_until = NULL WHERE user_id = %s",
            (row["user_id"],),
        )
        token = secrets.token_urlsafe(32)
        await conn.execute(
            "INSERT INTO sessions (token_sha256, user_id, expires_at) VALUES (%s, %s, %s)",
            (sha256_text(token), row["user_id"], now + SESSION_LIFETIME),
        )
        actor = _actor(row)
        await audit(conn, actor, "session.login", str(actor.user_id))
        return token, actor

    async def _record_failure(
        self, conn: Connection, row: dict[str, Any], now: datetime, *, locked: bool
    ) -> None:
        failures = row["failed_logins"] + (0 if locked else 1)
        lock_until = now + LOCKOUT if failures >= MAX_FAILED_LOGINS and not locked else None
        await conn.execute(
            "UPDATE users SET failed_logins = %s,"
            " locked_until = COALESCE(%s, locked_until) WHERE user_id = %s",
            (0 if lock_until else failures, lock_until, row["user_id"]),
        )
        detail = {"locked": lock_until is not None or locked}
        await tenant_audit(
            conn, row["tenant_id"], "session.login_failed", str(row["user_id"]), detail
        )

    async def resolve_session(self, token: str) -> Actor:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT u.* FROM sessions s JOIN users u ON u.user_id = s.user_id"
                    " WHERE s.token_sha256 = %s AND s.revoked_at IS NULL"
                    " AND s.expires_at > now() AND u.is_active",
                    (sha256_text(token),),
                )
            ).fetchone()
        if row is None:
            raise AuthenticationError("invalid or expired session")
        return _actor(row)

    async def logout(self, token: str, actor: Actor) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE sessions SET revoked_at = now() WHERE token_sha256 = %s AND user_id = %s",
                (sha256_text(token), actor.user_id),
            )
            await audit(conn, actor, "session.logout", str(actor.user_id))

    async def create_matter(self, actor: Actor, name: str) -> uuid.UUID:
        actor.require(Permission.CREATE_MATTER)
        matter_id = uuid.uuid4()
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO matters (matter_id, tenant_id, name, created_by)"
                " VALUES (%s, %s, %s, %s)",
                (matter_id, actor.tenant_id, name, actor.user_id),
            )
            await conn.execute(
                "INSERT INTO matter_members (matter_id, user_id) VALUES (%s, %s)",
                (matter_id, actor.user_id),
            )
            await audit(conn, actor, "matter.create", str(matter_id))
        return matter_id

    async def add_member(self, actor: Actor, matter_id: uuid.UUID, user_id: uuid.UUID) -> None:
        await self.require_matter(actor, matter_id, Permission.CREATE_MATTER)
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute("SELECT tenant_id FROM users WHERE user_id = %s", (user_id,))
            ).fetchone()
            if row is None or row["tenant_id"] != actor.tenant_id:
                raise AuthorizationError("user is not in this tenant")
            await conn.execute(
                "INSERT INTO matter_members (matter_id, user_id) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                (matter_id, user_id),
            )
            await audit(conn, actor, "matter.add_member", str(matter_id), {"user_id": str(user_id)})

    async def require_matter(
        self, actor: Actor, matter_id: uuid.UUID, permission: Permission
    ) -> None:
        """Authorize ``permission`` on the matter: same tenant and a member of the matter."""
        actor.require(permission)
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT 1 FROM matters m JOIN matter_members mm ON mm.matter_id = m.matter_id"
                    " WHERE m.matter_id = %s AND m.tenant_id = %s AND mm.user_id = %s",
                    (matter_id, actor.tenant_id, actor.user_id),
                )
            ).fetchone()
        if row is None:
            # Same message whether the matter is missing or belongs to someone else.
            raise AuthorizationError("matter not found")

    async def record_denial(
        self, who: tuple[str, uuid.UUID | None], target: str, reason: str
    ) -> None:
        """Audit a refused request (tenant, actor) in its own committed transaction."""
        async with self._db.transaction() as conn:
            await append_denial(conn, who, target, {"reason": reason})

    async def limited_denials(self, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """Minutes in which refusals were counted rather than recorded one by one."""
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT actor_id, window_start, denials, denials - %s AS not_itemized"
                    " FROM denial_windows WHERE tenant_id = %s AND denials > %s"
                    " ORDER BY window_start DESC, actor_id LIMIT %s",
                    (MAX_DENIAL_ROWS, tenant_id, MAX_DENIAL_ROWS, limit),
                )
            ).fetchall()
        return [dict(r) for r in rows]

    async def may_run(self, user_id: uuid.UUID, tenant_id: str, matter_id: uuid.UUID) -> bool:
        """Whether a run's creator is still active, in the tenant, a member of the matter and
        allowed to run workflows. Checked before every step a worker executes."""
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    "SELECT u.* FROM users u"
                    " JOIN matter_members mm ON mm.user_id = u.user_id"
                    " JOIN matters m ON m.matter_id = mm.matter_id"
                    " WHERE u.user_id = %s AND u.is_active AND u.tenant_id = %s"
                    " AND m.tenant_id = %s AND m.matter_id = %s",
                    (user_id, tenant_id, tenant_id, matter_id),
                )
            ).fetchone()
        return row is not None and _actor(row).can(Permission.RUN_WORKFLOW)

    async def matters_for(self, actor: Actor) -> list[dict[str, Any]]:
        actor.require(Permission.VIEW_MATTER)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT m.matter_id, m.name, m.created_at FROM matters m"
                    " JOIN matter_members mm ON mm.matter_id = m.matter_id"
                    " WHERE m.tenant_id = %s AND mm.user_id = %s ORDER BY m.created_at DESC",
                    (actor.tenant_id, actor.user_id),
                )
            ).fetchall()
        return [dict(r) for r in rows]


def _actor(row: dict[str, Any]) -> Actor:
    return Actor(
        user_id=row["user_id"],
        tenant_id=row["tenant_id"],
        role=Role(row["role"]),
        email=row["email"],
    )
