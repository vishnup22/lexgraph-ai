"""PostgreSQL connection management.

All queries use psycopg parameter binding; SQL is never assembled from input values.
Every write runs inside :meth:`Database.transaction`, which commits on success and rolls
back on any exception.

PostgreSQL cannot store NUL characters. That refusal is raised as ``InvalidTextError``
without its cause, because the driver's message quotes the offending text and would carry
document content into logs. The driver itself refuses a NUL in text; JSON is checked here,
because the server would quote the rejected document in its own log.
"""

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection, DataError
from psycopg.errors import UntranslatableCharacter
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import set_json_dumps
from psycopg_pool import AsyncConnectionPool

from lexgraph.common.errors import InvalidTextError

Connection = AsyncConnection[DictRow]
_NUL_MESSAGE = "text contains a NUL character"
# The JSON escape of a NUL, not an escaped backslash followed by the text "u0000".
_JSON_NUL = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")


def _json_dumps(value: Any) -> str:
    text = json.dumps(value)
    if _JSON_NUL.search(text):
        raise InvalidTextError(_NUL_MESSAGE)
    return text


async def _configure(connection: Connection) -> None:
    set_json_dumps(_json_dumps, connection)


class Database:
    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self._pool: AsyncConnectionPool[Connection] = AsyncConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={"row_factory": dict_row, "autocommit": False},
            connection_class=AsyncConnection[DictRow],
            timeout=10.0,
            configure=_configure,
        )

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=30.0)

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Connection]:
        try:
            async with self._pool.connection() as connection, connection.transaction():
                yield connection
        except DataError as error:
            if isinstance(error, UntranslatableCharacter) or "NUL" in str(error):
                raise InvalidTextError(_NUL_MESSAGE) from None
            raise

    async def ping(self) -> bool:
        async with self.transaction() as connection:
            row = await (await connection.execute("SELECT 1 AS ok")).fetchone()
        return row is not None and row["ok"] == 1
