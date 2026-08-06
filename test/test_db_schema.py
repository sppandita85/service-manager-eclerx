"""Schema shape, constraints, and the seed data guarantees the app relies on."""

from __future__ import annotations

import psycopg
import pytest

from app.db.models import CATEGORIES, CHANNELS, PRIORITIES, SEVERITIES, STATUSES

pytestmark = pytest.mark.db


EXPECTED_COLUMNS = {
    "issues_resolutions": {
        "id": "integer",
        "issue_code": "text",
        "category": "text",
        "issue_title": "text",
        "issue_description": "text",
        "symptoms": "text",
        "resolution_steps": "text",
        "severity": "text",
        "avg_resolution_minutes": "integer",
        "keywords": "ARRAY",
        "created_at": "timestamp with time zone",
    },
    "requests": {
        "id": "integer",
        "request_ref": "text",
        "customer_name": "text",
        "customer_email": "text",
        "channel": "text",
        "subject": "text",
        "body": "text",
        "priority": "text",
        "status": "text",
        "received_at": "timestamp with time zone",
    },
    "resolution_log": {
        "id": "integer",
        "request_id": "integer",
        "matched_issue_id": "integer",
        "match_score": "numeric",
        "proposed_resolution": "text",
        "agent_confidence": "numeric",
        "manager_action": "text",
        "processing_seconds": "numeric",
        "created_at": "timestamp with time zone",
    },
    "sent_emails": {
        "id": "integer",
        "request_id": "integer",
        "resolution_log_id": "integer",
        "recipient_name": "text",
        "recipient_email": "text",
        "subject": "text",
        "body": "text",
        "sent_at": "timestamp with time zone",
    },
}


@pytest.mark.parametrize("table", sorted(EXPECTED_COLUMNS))
def test_table_exists(db_conn, table):
    row = db_conn.execute(
        "SELECT 1 AS ok FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchone()
    assert row is not None, f"table {table} is missing"


@pytest.mark.parametrize("table", sorted(EXPECTED_COLUMNS))
def test_columns_and_types(db_conn, table):
    rows = db_conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    actual = {r["column_name"]: r["data_type"] for r in rows}

    for column, expected_type in EXPECTED_COLUMNS[table].items():
        assert column in actual, f"{table}.{column} is missing"
        assert (
            actual[column] == expected_type
        ), f"{table}.{column} is {actual[column]}, expected {expected_type}"


def test_generated_search_columns_exist(db_conn):
    """The search depends on both generated columns being STORED, not virtual."""
    rows = db_conn.execute(
        "SELECT column_name, is_generated FROM information_schema.columns "
        "WHERE table_name = 'issues_resolutions' "
        "AND column_name IN ('search_document', 'trgm_document')"
    ).fetchall()
    generated = {r["column_name"]: r["is_generated"] for r in rows}
    assert generated == {"search_document": "ALWAYS", "trgm_document": "ALWAYS"}


def test_pg_trgm_installed(db_conn):
    """word_similarity() in the search is unavailable without this extension."""
    row = db_conn.execute("SELECT 1 AS ok FROM pg_extension WHERE extname = 'pg_trgm'").fetchone()
    assert row is not None, "pg_trgm is not installed in this database"


@pytest.mark.parametrize(
    "index_name",
    [
        "idx_requests_status",
        "idx_requests_received_at",
        "idx_issues_keywords_gin",
        "idx_issues_search_document_gin",
        "idx_issues_trgm_document",
        "idx_sent_emails_sent_at",
        "idx_sent_emails_request_id",
    ],
)
def test_expected_indexes_exist(db_conn, index_name):
    row = db_conn.execute(
        "SELECT 1 AS ok FROM pg_indexes WHERE schemaname = 'public' AND indexname = %s",
        (index_name,),
    ).fetchone()
    assert row is not None, f"index {index_name} is missing"


# --- constraints -----------------------------------------------------------


def test_issue_code_is_unique(db_conn, issue_by_code):
    existing = issue_by_code("NET-001")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db_conn.execute(
            "INSERT INTO issues_resolutions (issue_code, category, issue_title, "
            "issue_description, symptoms, resolution_steps, severity, avg_resolution_minutes) "
            "VALUES (%s, 'Network', 't', 'd', 's', 'r', 'Low', 10)",
            (existing["issue_code"],),
        )


def test_request_ref_is_unique(db_conn, request_by_ref):
    existing = request_by_ref("REQ-1001")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db_conn.execute(
            "INSERT INTO requests (request_ref, customer_name, customer_email, channel, "
            "subject, body, priority) VALUES (%s, 'n', 'e@x.com', 'Email', 's', 'b', 'Low')",
            (existing["request_ref"],),
        )


def test_resolution_log_request_fk_is_enforced(db_conn):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db_conn.execute(
            "INSERT INTO resolution_log (request_id, proposed_resolution) VALUES (%s, 'x')",
            (10**9,),
        )


def test_resolution_log_issue_fk_is_enforced(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db_conn.execute(
            "INSERT INTO resolution_log (request_id, matched_issue_id, proposed_resolution) "
            "VALUES (%s, %s, 'x')",
            (request["id"], 10**9),
        )


def _insert_log(db_conn, request_id):
    return db_conn.execute(
        "INSERT INTO resolution_log (request_id, proposed_resolution) VALUES (%s, 'x') "
        "RETURNING id",
        (request_id,),
    ).fetchone()["id"]


def test_sent_emails_request_fk_is_enforced(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    log_id = _insert_log(db_conn, request["id"])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db_conn.execute(
            "INSERT INTO sent_emails "
            "(request_id, resolution_log_id, recipient_name, recipient_email, subject, body) "
            "VALUES (%s, %s, 'n', 'e@x.com', 's', 'b')",
            (10**9, log_id),
        )


def test_sent_emails_resolution_log_fk_is_enforced(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db_conn.execute(
            "INSERT INTO sent_emails "
            "(request_id, resolution_log_id, recipient_name, recipient_email, subject, body) "
            "VALUES (%s, %s, 'n', 'e@x.com', 's', 'b')",
            (request["id"], 10**9),
        )


def test_sent_emails_body_cannot_be_blank(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    log_id = _insert_log(db_conn, request["id"])
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO sent_emails "
            "(request_id, resolution_log_id, recipient_name, recipient_email, subject, body) "
            "VALUES (%s, %s, 'n', 'e@x.com', 's', '   ')",
            (request["id"], log_id),
        )


def test_deleting_a_request_cascades_to_its_sent_emails(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    log_id = _insert_log(db_conn, request["id"])
    db_conn.execute(
        "INSERT INTO sent_emails "
        "(request_id, resolution_log_id, recipient_name, recipient_email, subject, body) "
        "VALUES (%s, %s, 'n', 'e@x.com', 's', 'b')",
        (request["id"], log_id),
    )
    db_conn.execute("DELETE FROM requests WHERE id = %s", (request["id"],))
    remaining = db_conn.execute(
        "SELECT count(*) AS n FROM sent_emails WHERE request_id = %s", (request["id"],)
    ).fetchone()
    assert remaining["n"] == 0


@pytest.mark.parametrize(
    ("column", "bad_value"),
    [("channel", "Carrier Pigeon"), ("priority", "Whenever"), ("status", "Maybe")],
)
def test_request_enum_columns_reject_invalid_values(db_conn, column, bad_value):
    values = {
        "channel": "Email",
        "priority": "Low",
        "status": "New",
        column: bad_value,
    }
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO requests (request_ref, customer_name, customer_email, channel, "
            "subject, body, priority, status) "
            "VALUES ('REQ-BAD', 'n', 'e@x.com', %(channel)s, 's', 'b', %(priority)s, %(status)s)",
            values,
        )


@pytest.mark.parametrize(
    ("column", "bad_value"), [("category", "Astrology"), ("severity", "Apocalyptic")]
)
def test_issue_enum_columns_reject_invalid_values(db_conn, column, bad_value):
    values = {"category": "Network", "severity": "Low", column: bad_value}
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO issues_resolutions (issue_code, category, issue_title, "
            "issue_description, symptoms, resolution_steps, severity, avg_resolution_minutes) "
            "VALUES ('ZZZ-999', %(category)s, 't', 'd', 's', 'r', %(severity)s, 10)",
            values,
        )


def test_manager_action_rejects_invalid_value(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO resolution_log (request_id, proposed_resolution, manager_action) "
            "VALUES (%s, 'x', 'Considered')",
            (request["id"],),
        )


@pytest.mark.parametrize("bad_confidence", [-0.1, 1.5])
def test_agent_confidence_must_be_a_probability(db_conn, request_by_ref, bad_confidence):
    request = request_by_ref("REQ-1001")
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO resolution_log (request_id, proposed_resolution, agent_confidence) "
            "VALUES (%s, 'x', %s)",
            (request["id"], bad_confidence),
        )


def test_resolution_steps_cannot_be_blank(db_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute(
            "INSERT INTO issues_resolutions (issue_code, category, issue_title, "
            "issue_description, symptoms, resolution_steps, severity, avg_resolution_minutes) "
            "VALUES ('ZZZ-998', 'Network', 't', 'd', 's', '   ', 'Low', 10)"
        )


def test_deleting_a_request_cascades_to_its_log_rows(db_conn, request_by_ref):
    request = request_by_ref("REQ-1001")
    db_conn.execute(
        "INSERT INTO resolution_log (request_id, proposed_resolution) VALUES (%s, 'x')",
        (request["id"],),
    )
    db_conn.execute("DELETE FROM requests WHERE id = %s", (request["id"],))
    remaining = db_conn.execute(
        "SELECT count(*) AS n FROM resolution_log WHERE request_id = %s", (request["id"],)
    ).fetchone()
    assert remaining["n"] == 0


# --- seed data -------------------------------------------------------------


def test_seed_has_at_least_25_issues(db_conn):
    row = db_conn.execute("SELECT count(*) AS n FROM issues_resolutions").fetchone()
    assert row["n"] >= 25


def test_seed_has_at_least_20_requests(db_conn):
    row = db_conn.execute("SELECT count(*) AS n FROM requests").fetchone()
    assert row["n"] >= 20


def test_every_category_is_represented(db_conn):
    rows = db_conn.execute("SELECT DISTINCT category FROM issues_resolutions").fetchall()
    assert {r["category"] for r in rows} == set(CATEGORIES)


@pytest.mark.parametrize(
    ("table", "column", "allowed"),
    [
        ("issues_resolutions", "severity", SEVERITIES),
        ("requests", "channel", CHANNELS),
        ("requests", "priority", PRIORITIES),
        ("requests", "status", STATUSES),
    ],
)
def test_seed_values_stay_within_the_allowed_set(db_conn, table, column, allowed):
    # Identifiers here are a fixed parametrize list, never user input.
    rows = db_conn.execute(f"SELECT DISTINCT {column} AS v FROM {table}").fetchall()  # noqa: S608
    assert {r["v"] for r in rows} <= set(allowed)


def test_no_issue_has_empty_resolution_steps_or_keywords(db_conn):
    row = db_conn.execute(
        "SELECT count(*) AS n FROM issues_resolutions "
        "WHERE resolution_steps IS NULL OR length(btrim(resolution_steps)) = 0 "
        "   OR keywords IS NULL OR cardinality(keywords) = 0"
    ).fetchone()
    assert row["n"] == 0


def test_resolutions_are_multi_step(db_conn):
    """The spec asks for realistic multi-step resolutions, and compose_resolution's
    no-invention guarantee is only meaningful if there are several steps to keep."""
    row = db_conn.execute(
        "SELECT count(*) AS n FROM issues_resolutions "
        "WHERE array_length(string_to_array(resolution_steps, E'\\n'), 1) < 3"
    ).fetchone()
    assert row["n"] == 0, "every knowledge base article should have at least 3 steps"


@pytest.mark.parametrize("ref", ["REQ-1018", "REQ-1019", "REQ-1020", "REQ-1021"])
def test_deliberate_edge_case_requests_are_seeded(db_conn, ref):
    row = db_conn.execute("SELECT 1 AS ok FROM requests WHERE request_ref = %s", (ref,)).fetchone()
    assert row is not None, f"edge case request {ref} is missing from the seed"
