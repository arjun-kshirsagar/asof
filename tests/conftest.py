import os
import uuid

import asyncpg
import pytest

from core.db import DEFAULT_URL, SCHEMA_SQL


@pytest.fixture
async def conn():
    """A connection inside a throwaway schema. Skips if Postgres isn't running."""
    url = os.environ.get("ASOF_TEST_DATABASE_URL", DEFAULT_URL)
    try:
        c = await asyncpg.connect(url, timeout=3)
    except (OSError, asyncpg.PostgresError) as e:
        pytest.skip(f"Postgres not reachable at {url}: {e}  (run: docker compose up -d)")
    schema = f"test_{uuid.uuid4().hex[:10]}"
    await c.execute(f"CREATE SCHEMA {schema}")
    await c.execute(f"SET search_path TO {schema}")
    await c.execute(SCHEMA_SQL)
    try:
        yield c
    finally:
        await c.execute(f"DROP SCHEMA {schema} CASCADE")
        await c.close()
