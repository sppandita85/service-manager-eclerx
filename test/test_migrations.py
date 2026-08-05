"""The migration runner: discovery, ordering, idempotency, and failure handling."""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from migrations import runner

pytestmark = pytest.mark.db


def test_discover_migrations_returns_numeric_order(tmp_path: Path):
    for name in ("010_c.sql", "002_b.sql", "001_a.sql", "notes.txt", "seed.sql"):
        (tmp_path / name).write_text("SELECT 1")

    found = [p.name for p in runner.discover_migrations(tmp_path)]

    assert found == ["001_a.sql", "002_b.sql", "010_c.sql"], "non NNN_*.sql files must be ignored"


def test_discovers_the_real_migration_files():
    names = [p.name for p in runner.discover_migrations()]
    assert names[:2] == ["001_create_schema.sql", "002_seed_data.sql"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@localhost:5432/service_manager_eclerx", "service_manager_eclerx"),
        ("postgresql://u:p@host/db_test?sslmode=disable", "db_test"),
    ],
)
def test_database_name_is_parsed_off_the_url(url, expected):
    assert runner.database_name_from_url(url) == expected


def test_checksum_is_stable_and_content_sensitive(tmp_path: Path):
    path = tmp_path / "001_x.sql"
    path.write_text("SELECT 1")
    first = runner.checksum(path)

    assert runner.checksum(path) == first

    path.write_text("SELECT 2")
    assert runner.checksum(path) != first


def test_ledger_records_every_applied_migration(db_conn):
    rows = db_conn.execute("SELECT filename, checksum FROM schema_migrations").fetchall()
    recorded = {r["filename"] for r in rows}
    expected = {p.name for p in runner.discover_migrations()}
    assert recorded == expected


def test_rerunning_is_a_no_op(migrated_database):
    """The core idempotency guarantee the CD pipeline depends on: it re-runs the
    runner against a database of unknown state on every deploy."""
    before = runner.row_counts(migrated_database)

    applied = runner.run_migrations(migrated_database)

    assert applied == [], "an already-migrated database should apply nothing"
    assert runner.row_counts(migrated_database) == before


def test_replaying_the_sql_files_directly_does_not_duplicate_rows(migrated_database):
    """Idempotency must not depend only on the ledger — the SQL files are written to
    be safe on their own, and this is what proves it."""
    before = runner.row_counts(migrated_database)

    with psycopg.connect(migrated_database) as conn:
        for path in runner.discover_migrations():
            conn.execute(path.read_text())
        conn.commit()

    assert runner.row_counts(migrated_database) == before


def test_create_database_is_idempotent(migrated_database):
    from app.config import get_settings

    admin = get_settings().admin_database_url
    assert runner.create_database(migrated_database, admin) is False, "it already exists"


def test_row_counts_covers_all_three_tables(migrated_database):
    counts = runner.row_counts(migrated_database)
    assert set(counts) == {"issues_resolutions", "requests", "resolution_log"}
    assert counts["issues_resolutions"] >= 25
    assert counts["requests"] >= 20


def test_a_failing_migration_rolls_back_and_leaves_no_ledger_row(migrated_database, tmp_path: Path):
    """A half-applied migration is the worst outcome for the CD pipeline: it would
    leave the database broken *and* claim success on the next run."""
    (tmp_path / "001_ok.sql").write_text(
        "CREATE TABLE IF NOT EXISTS migration_probe (id int PRIMARY KEY)"
    )
    (tmp_path / "002_boom.sql").write_text(
        "CREATE TABLE IF NOT EXISTS migration_probe_2 (id int PRIMARY KEY);\n"
        "SELECT this_function_does_not_exist();"
    )

    with pytest.raises(psycopg.errors.UndefinedFunction):
        runner.run_migrations(migrated_database, tmp_path)

    with psycopg.connect(migrated_database) as conn:
        ledger = conn.execute(
            "SELECT filename FROM schema_migrations WHERE filename LIKE '00%_boom.sql'"
        ).fetchall()
        table = conn.execute("SELECT to_regclass('public.migration_probe_2') AS t").fetchone()
        conn.execute("DROP TABLE IF EXISTS migration_probe")
        conn.commit()

    assert ledger == [], "a failed migration must not be recorded as applied"
    assert table[0] is None, "DDL from the failed file must be rolled back"


def test_main_reports_counts(migrated_database, capsys):
    exit_code = runner.main(["--database-url", migrated_database])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "issues_resolutions" in output
    assert "0 migration(s) applied" in output
