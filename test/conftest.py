"""Shared fixtures.

The whole suite runs against a *separate* database — service_manager_eclerx_test by
default — which is created and migrated once per session. The real
service_manager_eclerx is never touched by pytest; only the CD pipeline migrates
that one.

DATABASE_URL is redirected before app.config is imported. python-dotenv's
load_dotenv() does not override variables already present in the environment, so
setting it here wins over .env.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

# --- must run before any `app.` import -------------------------------------


def _test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    base = os.environ.get(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/service_manager_eclerx"
    )
    head, _, name = base.rpartition("/")
    name = name.split("?")[0]
    suffix = "" if name.endswith("_test") else "_test"
    return f"{head}/{name}{suffix}"


TEST_DATABASE_URL = _test_database_url()
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import psycopg  # noqa: E402
from fakes import BrokenLLM, FakeLLM  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app.agent.state import build_initial_state  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import connection as db_connection  # noqa: E402
from migrations import runner  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> Iterator[str]:
    """Create and migrate the test database once, then drop it at the end.

    Session-scoped and autouse: every test, including the pure unit ones, benefits
    from settings already pointing at the test database, and building the schema
    once keeps the db-marked tests fast.
    """
    settings = get_settings()
    assert settings.database_url == TEST_DATABASE_URL, (
        "tests must not run against the application database — " f"got {settings.database_url}"
    )

    runner.create_database(TEST_DATABASE_URL, settings.admin_database_url)
    runner.run_migrations(TEST_DATABASE_URL)

    yield TEST_DATABASE_URL

    db_connection.close_pool()
    if os.environ.get("KEEP_TEST_DATABASE", "").lower() not in {"1", "true", "yes"}:
        runner.drop_database(TEST_DATABASE_URL, settings.admin_database_url)


@pytest.fixture
def db_conn(migrated_database: str) -> Iterator[psycopg.Connection]:
    """A connection wrapped in a transaction that is always rolled back.

    Tests that pass this into a queries.* call leave no residue at all, however
    they fail. Queries called *without* a conn use the pool and commit — those
    tests take `clean_slate` instead.
    """
    with psycopg.connect(migrated_database, row_factory=dict_row) as conn:
        yield conn
        conn.rollback()


@pytest.fixture
def clean_slate(migrated_database: str) -> Iterator[None]:
    """For tests that go through the pool and therefore commit.

    Clears the audit log and returns every request to New, before and after, so
    committed writes cannot leak between tests.
    """

    def reset() -> None:
        with psycopg.connect(migrated_database) as conn:
            conn.execute("DELETE FROM resolution_log")
            conn.execute("UPDATE requests SET status = 'New' WHERE status <> 'New'")
            conn.commit()

    reset()
    yield
    reset()
    db_connection.close_pool()


@pytest.fixture
def request_by_ref(db_conn: psycopg.Connection):
    """Look up a seeded request by its reference, e.g. request_by_ref("REQ-1002")."""

    def _lookup(ref: str) -> dict[str, Any]:
        row = db_conn.execute("SELECT * FROM requests WHERE request_ref = %s", (ref,)).fetchone()
        assert row is not None, f"seed data is missing {ref}"
        return row

    return _lookup


@pytest.fixture
def issue_by_code(db_conn: psycopg.Connection):
    def _lookup(code: str) -> dict[str, Any]:
        row = db_conn.execute(
            "SELECT * FROM issues_resolutions WHERE issue_code = %s", (code,)
        ).fetchone()
        assert row is not None, f"seed data is missing {code}"
        return row

    return _lookup


# ---------------------------------------------------------------------------
# LLM fakes — no test in the suite makes a live Ollama call.
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def broken_llm() -> BrokenLLM:
    return BrokenLLM()


@pytest.fixture
def initial_state():
    """build_initial_state applied to a seeded request row."""

    def _build(request: dict[str, Any]):
        return build_initial_state(request)

    return _build
