"""Pooled Postgres connections for the service_manager_eclerx database.

A single lazily-created ConnectionPool is shared by the Streamlit process; every
caller borrows a connection through get_conn(), which commits on success and rolls
back on any exception.
"""

from __future__ import annotations

import atexit
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings


class DatabaseUnavailable(RuntimeError):
    """Raised when Postgres cannot be reached, so the UI can show a friendly banner
    naming the service instead of leaking a psycopg stack trace at the manager."""


_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def get_pool() -> ConnectionPool:
    """Create the pool on first use. Streamlit re-runs the script on every
    interaction, so building the pool at import time would be wasteful and would
    make an unreachable database an import error rather than a handled one."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                settings = get_settings()
                _pool = ConnectionPool(
                    conninfo=settings.database_url,
                    min_size=1,
                    max_size=8,
                    kwargs={"row_factory": dict_row},
                    open=False,
                )
                try:
                    _pool.open(wait=True, timeout=10)
                except psycopg.OperationalError as exc:
                    _pool = None
                    raise DatabaseUnavailable(_unreachable_message(exc)) from exc
    return _pool


def close_pool() -> None:
    """Release pooled connections. Registered atexit, and called by test teardown."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


atexit.register(close_pool)


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    """Borrow a pooled connection. Commits on clean exit, rolls back on exception."""
    pool = get_pool()
    try:
        with pool.connection() as conn:
            yield conn
    except psycopg.OperationalError as exc:
        raise DatabaseUnavailable(_unreachable_message(exc)) from exc


def _unreachable_message(exc: Exception) -> str:
    settings = get_settings()
    return (
        f"Cannot reach Postgres at {settings.database_url} ({exc}). "
        "Is the `postgres` container running, and has `python -m migrations.runner` been run?"
    )
