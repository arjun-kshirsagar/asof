import os
from pathlib import Path

import asyncpg

SCHEMA_SQL = (Path(__file__).parent / "schema.sql").read_text()
DEFAULT_URL = "postgresql://asof:asof@localhost:5433/asof"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


async def create_pool(url: str | None = None, **kw) -> asyncpg.Pool:
    return await asyncpg.create_pool(url or database_url(), min_size=1, max_size=kw.pop("max_size", 10), **kw)


async def apply_schema(conn: asyncpg.Connection) -> None:
    await conn.execute(SCHEMA_SQL)
