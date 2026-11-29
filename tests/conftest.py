"""Fixtures for tests against a disposable PostgreSQL 17 with pgvector (docs/spec.md 9.4).

The database comes only from PGR_TEST_DSN, which must set every connection parameter,
so the libpq variables of a developer's shell (often a real instance) are never used.
`scripts/test-db.sh` starts a suitable local container. Without PGR_TEST_DSN the
database tests are skipped, unless PGR_TEST_REQUIRE_DB is set (CI), where they fail.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql

REQUIRED_KEYS = ("host", "port", "user", "dbname", "sslmode")


def _dsn() -> str | None:
    dsn = os.environ.get("PGR_TEST_DSN")
    if not dsn:
        if os.environ.get("PGR_TEST_REQUIRE_DB"):
            pytest.fail("PGR_TEST_REQUIRE_DB is set but PGR_TEST_DSN is not")
        return None
    given = psycopg.conninfo.conninfo_to_dict(dsn)
    missing = [k for k in REQUIRED_KEYS if k not in given]
    if missing:
        pytest.fail(f"PGR_TEST_DSN must set {', '.join(missing)} explicitly")
    return dsn


@pytest.fixture(scope="session")
def test_dsn() -> str:
    dsn = _dsn()
    if dsn is None:
        pytest.skip("no test database: set PGR_TEST_DSN (see scripts/test-db.sh)")
    return dsn


@pytest.fixture
def conn(test_dsn: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(test_dsn, autocommit=True) as c:
        yield c


@pytest.fixture
def schema(conn: psycopg.Connection) -> Iterator[str]:
    """A fresh schema name, dropped after the test."""
    name = f"t_{uuid.uuid4().hex[:12]}"
    yield name
    conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))
