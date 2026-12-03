"""python -m core.db init  — create tables."""
import asyncio
import sys

import asyncpg

from core.db import apply_schema, database_url


async def main() -> None:
    if sys.argv[1:] != ["init"]:
        sys.exit("usage: python -m core.db init")
    conn = await asyncpg.connect(database_url())
    try:
        await apply_schema(conn)
        print("schema applied")
    finally:
        await conn.close()


asyncio.run(main())
