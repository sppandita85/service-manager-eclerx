"""Idempotent migration runner.

Applies every migrations/NNN_*.sql file in filename order, tracking what has run in
a `schema_migrations` ledger so a re-run is a no-op. Each file is additionally
written to be safe on its own (IF NOT EXISTS / ON CONFLICT DO NOTHING), so the
ledger is a fast path rather than the only line of defence — the CD pipeline can
re-run this against a database of unknown state and get a predictable result.

Usage:
    python -m migrations.runner                    # migrate DATABASE_URL
    python -m migrations.runner --create-db        # create the database first
    python -m migrations.runner --database-url ... # override the target
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent

LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename    TEXT        PRIMARY KEY,
    checksum    TEXT        NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    duration_ms INTEGER     NOT NULL
)
"""


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    """Every NNN_*.sql in the directory, ordered by the numeric prefix."""
    return sorted(p for p in directory.glob("[0-9][0-9][0-9]_*.sql") if p.is_file())


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def database_name_from_url(url: str) -> str:
    return url.rsplit("/", 1)[-1].split("?")[0]


def create_database(database_url: str, admin_url: str) -> bool:
    """Create the target database if absent. Returns True if it created one.

    CREATE DATABASE cannot run inside a transaction block, hence autocommit, and
    cannot run while connected to the database being created, hence admin_url.
    """
    name = database_name_from_url(database_url)
    with psycopg.connect(admin_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            return False
        # Identifiers cannot be parameterised; psycopg.sql.Identifier quotes it safely.
        conn.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
        return True


def drop_database(database_url: str, admin_url: str) -> bool:
    """Drop the target database if present. Used by CI teardown, never by CD."""
    name = database_name_from_url(database_url)
    with psycopg.connect(admin_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            return False
        conn.execute(
            psycopg.sql.SQL("DROP DATABASE {} WITH (FORCE)").format(psycopg.sql.Identifier(name))
        )
        return True


def applied_migrations(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute("SELECT filename FROM schema_migrations").fetchall()
    return {r["filename"] for r in rows}


def run_migrations(database_url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply any unapplied migrations. Returns the filenames actually applied.

    Each file runs inside its own transaction together with its ledger insert, so a
    failure half-way through one file leaves neither partial DDL nor a ledger row
    claiming it succeeded.
    """
    applied: list[str] = []
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        conn.execute(LEDGER_DDL)
        conn.commit()
        already = applied_migrations(conn)

        for path in discover_migrations(directory):
            if path.name in already:
                print(f"  = {path.name} (already applied)")
                continue

            started = time.monotonic()
            try:
                conn.execute(path.read_text())
                duration_ms = int((time.monotonic() - started) * 1000)
                conn.execute(
                    "INSERT INTO schema_migrations (filename, checksum, duration_ms) "
                    "VALUES (%s, %s, %s) ON CONFLICT (filename) DO NOTHING",
                    (path.name, checksum(path), duration_ms),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                print(f"  ! {path.name} FAILED — rolled back", file=sys.stderr)
                raise

            print(f"  + {path.name} applied in {duration_ms}ms")
            applied.append(path.name)

    return applied


def row_counts(database_url: str) -> dict[str, int]:
    """Row counts for the three tables — printed after a run, asserted by the suite."""
    counts: dict[str, int] = {}
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        for table in ("issues_resolutions", "requests", "resolution_log"):
            # Table names here are a fixed literal tuple, never user input.
            row = conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()  # noqa: S608
            counts[table] = row["n"]
    return counts


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=settings.database_url)
    parser.add_argument("--admin-database-url", default=settings.admin_database_url)
    parser.add_argument(
        "--create-db",
        action="store_true",
        help="create the target database first if it does not exist",
    )
    parser.add_argument(
        "--drop-db",
        action="store_true",
        help="drop the target database and exit (CI teardown only)",
    )
    args = parser.parse_args(argv)

    target = database_name_from_url(args.database_url)

    if args.drop_db:
        dropped = drop_database(args.database_url, args.admin_database_url)
        print(f"database {target}: {'dropped' if dropped else 'did not exist'}")
        return 0

    if args.create_db:
        created = create_database(args.database_url, args.admin_database_url)
        print(f"database {target}: {'created' if created else 'already exists'}")

    print(f"migrating {target}")
    applied = run_migrations(args.database_url)
    print(f"{len(applied)} migration(s) applied")

    for table, n in row_counts(args.database_url).items():
        print(f"  {table:<22} {n:>5} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
