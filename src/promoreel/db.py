"""The pool and the migrations, copied from koi-market (db.py). Sharing them as a library is
still an open decision; two small functions do not settle it."""

import re
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

_LOCK = 0x656E64  # "end"


async def open_pool(url: str, *, schema: str | None = None) -> AsyncConnectionPool:
    """An opened pool; with `schema`, every connection's search_path is that schema."""
    kwargs: dict[str, str] = {}
    if schema is not None:
        if not re.fullmatch(r"[A-Za-z0-9_]+", schema):
            raise ValueError(f"not a schema name: {schema!r}")
        kwargs["options"] = f"-c search_path={schema}"
    pool: AsyncConnectionPool = AsyncConnectionPool(url, kwargs=kwargs, open=False)
    await pool.open(wait=True)
    return pool


async def migrate(pool: AsyncConnectionPool, directory: Path | None = None) -> list[str]:
    """Apply the not-yet-recorded *.sql files in name order, all in one transaction."""
    directory = directory or Path(__file__).parent / "migrations"
    applied: list[str] = []
    async with pool.connection() as conn:  # commits on success, rolls back on any error
        await conn.execute("select pg_advisory_xact_lock(%s)", (_LOCK,))
        await conn.execute(
            "create table if not exists schema_migrations "
            "(name text primary key, applied_at timestamptz not null default now())"
        )
        cur = await conn.execute("select name from schema_migrations")
        done = {r[0] for r in await cur.fetchall()}
        for path in sorted(directory.glob("*.sql")):
            if path.name in done:
                continue
            await conn.execute(path.read_text().encode())
            await conn.execute("insert into schema_migrations (name) values (%s)", (path.name,))
            applied.append(path.name)
    return applied
