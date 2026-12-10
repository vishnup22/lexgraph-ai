"""Forward-only SQL migrations.

Migrations are ``NNNN_name.sql`` files in ``persistence/migrations``. All pending migrations
are applied in one transaction (PostgreSQL DDL is transactional) under an advisory lock, so a
failure leaves the schema unchanged and concurrent runners cannot interleave.
Applied migrations are recorded with their SHA-256; if an applied file later changes, the
runner refuses to continue instead of silently diverging from the database.
"""

import re
from dataclasses import dataclass
from importlib import resources

from lexgraph.common.errors import IntegrityError
from lexgraph.common.hashing import sha256_text
from lexgraph.persistence.database import Database

_FILENAME = re.compile(r"^(?P<version>\d{4})_[a-z0-9_]+\.sql$")
_LOCK_KEY = 0x4C455847  # "LEXG"


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


def load_migrations() -> list[Migration]:
    package = resources.files("lexgraph.persistence") / "migrations"
    migrations: list[Migration] = []
    for entry in package.iterdir():
        match = _FILENAME.match(entry.name)
        if match is None:
            continue
        sql = entry.read_text(encoding="utf-8")
        migrations.append(Migration(int(match["version"]), entry.name, sql, sha256_text(sql)))
    migrations.sort(key=lambda m: m.version)
    versions = [m.version for m in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise IntegrityError(f"migration versions must be contiguous from 1, found {versions}")
    return migrations


async def apply_migrations(database: Database) -> list[str]:
    """Apply pending migrations; return the names applied in this call."""
    applied_now: list[str] = []
    async with database.transaction() as connection:
        await connection.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version integer PRIMARY KEY, name text NOT NULL, checksum char(64) NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        rows = await (
            await connection.execute("SELECT version, name, checksum FROM schema_migrations")
        ).fetchall()
        recorded = {row["version"]: row for row in rows}
        for migration in load_migrations():
            existing = recorded.get(migration.version)
            if existing is not None:
                if existing["checksum"] != migration.checksum:
                    raise IntegrityError(f"applied migration {migration.name} was modified")
                continue
            # Bytes: file contents are trusted repository SQL, executed without parameters.
            await connection.execute(migration.sql.encode("utf-8"))
            await connection.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                (migration.version, migration.name, migration.checksum),
            )
            applied_now.append(migration.name)
    return applied_now
