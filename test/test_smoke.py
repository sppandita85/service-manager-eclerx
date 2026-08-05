"""Smoke checks — run by cd.yml against the real deployment, not the test database.

Everything here is marked `smoke` and excluded from the CI run. Unlike the rest of
the suite these deliberately touch live services: Postgres, Ollama, and the running
Streamlit process. They answer one question — is the thing that was just deployed
actually working?

The Streamlit checks skip rather than fail when nothing is listening, so
`pytest -m smoke` is still meaningful before the app has been started (CD runs it
between migration and deploy, then again afterwards).
"""

from __future__ import annotations

import os

import psycopg
import pytest
import requests

from app.agent.llm import LLMUnavailable, OllamaClient
from app.config import get_settings

pytestmark = pytest.mark.smoke


def _live_database_url() -> str:
    """The real application database.

    conftest redirects DATABASE_URL at the test database so nothing else can touch
    production data. Smoke tests are the exception: they must check what was
    actually deployed, so they read the untouched value from the environment.
    """
    return os.environ.get("SMOKE_DATABASE_URL") or get_settings().database_url.replace("_test", "")


@pytest.fixture(scope="module")
def live_conn():
    url = _live_database_url()
    try:
        with psycopg.connect(url, connect_timeout=5) as conn:
            yield conn
    except psycopg.OperationalError as exc:
        pytest.fail(f"Postgres is unreachable at {url}: {exc}")


# --- Postgres --------------------------------------------------------------


def test_postgres_is_reachable(live_conn):
    assert live_conn.execute("SELECT 1").fetchone()[0] == 1


def test_the_application_database_exists_and_is_the_one_we_are_on(live_conn):
    current = live_conn.execute("SELECT current_database()").fetchone()[0]
    assert current == _live_database_url().rsplit("/", 1)[-1].split("?")[0]
    assert not current.endswith("_test"), "smoke tests must run against the real database"


@pytest.mark.parametrize("table", ["issues_resolutions", "requests", "resolution_log"])
def test_expected_tables_are_present(live_conn, table):
    exists = live_conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0]
    assert exists is not None, f"{table} is missing from the deployed database"


def test_pg_trgm_is_installed(live_conn):
    row = live_conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'").fetchone()
    assert row is not None


@pytest.mark.parametrize(("table", "minimum"), [("issues_resolutions", 25), ("requests", 20)])
def test_seed_row_counts_are_met(live_conn, table, minimum):
    # Fixed literals from parametrize, never user input.
    count = live_conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
    assert count >= minimum, f"{table} has {count} rows, expected at least {minimum}"


def test_the_migration_ledger_records_both_migrations(live_conn):
    rows = live_conn.execute("SELECT filename FROM schema_migrations").fetchall()
    names = {r[0] for r in rows}
    assert {"001_create_schema.sql", "002_seed_data.sql"} <= names


def test_the_request_queue_query_returns_rows(live_conn):
    """Post-deploy verification: the query the left pane runs must return data."""
    rows = live_conn.execute(
        "SELECT id, request_ref FROM requests ORDER BY received_at DESC LIMIT 10"
    ).fetchall()
    assert len(rows) > 0


def test_the_search_path_works_against_live_data(live_conn):
    """Exercises pg_trgm and the generated tsvector column on the deployed schema."""
    row = live_conn.execute(
        "SELECT count(*) FROM issues_resolutions "
        "WHERE search_document @@ plainto_tsquery('english', 'printer') "
        "   OR word_similarity('printr', trgm_document) > 0.5"
    ).fetchone()
    assert row[0] > 0


# --- Ollama ----------------------------------------------------------------


def test_ollama_is_reachable_and_the_configured_model_is_pulled():
    client = OllamaClient()
    try:
        models = client.available_models()
    except LLMUnavailable as exc:
        pytest.fail(str(exc))

    assert models, "Ollama is up but has no models at all"
    assert (
        client.has_model()
    ), f"{client.model} is not pulled. Available: {', '.join(sorted(models))}"


# --- Streamlit -------------------------------------------------------------


def _health_response():
    settings = get_settings()
    try:
        return requests.get(settings.health_url, timeout=5)
    except requests.RequestException:
        return None


@pytest.mark.streamlit
def test_streamlit_health_endpoint_responds_200():
    response = _health_response()
    if response is None:
        pytest.skip(f"nothing listening on {get_settings().health_url} yet")
    assert response.status_code == 200


@pytest.mark.streamlit
def test_streamlit_serves_the_application_page():
    settings = get_settings()
    if _health_response() is None:
        pytest.skip("Streamlit is not running")
    response = requests.get(f"http://localhost:{settings.streamlit_port}/", timeout=10)
    assert response.status_code == 200
    assert "streamlit" in response.text.lower()
