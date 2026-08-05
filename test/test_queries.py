"""The query layer: queue filtering, ordering, search quality, and injection safety."""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.db import queries

pytestmark = pytest.mark.db


# --- queue -----------------------------------------------------------------


def test_queue_returns_every_request_when_unfiltered(db_conn):
    rows = queries.fetch_requests(conn=db_conn)
    assert len(rows) >= 20


def test_queue_is_ordered_newest_first(db_conn):
    rows = queries.fetch_requests(conn=db_conn)
    received = [r["received_at"] for r in rows]
    assert received == sorted(received, reverse=True)


@pytest.mark.parametrize("status", ["New", "Resolved"])
def test_status_filter(db_conn, status):
    db_conn.execute("UPDATE requests SET status = 'Resolved' WHERE request_ref = 'REQ-1001'")

    rows = queries.fetch_requests(statuses=[status], conn=db_conn)

    assert rows, f"expected at least one {status} request"
    assert {r["status"] for r in rows} == {status}


def test_priority_filter(db_conn):
    rows = queries.fetch_requests(priorities=["Urgent"], conn=db_conn)
    assert rows
    assert {r["priority"] for r in rows} == {"Urgent"}


def test_channel_filter(db_conn):
    rows = queries.fetch_requests(channels=["Phone"], conn=db_conn)
    assert rows
    assert {r["channel"] for r in rows} == {"Phone"}


def test_filters_combine_as_and(db_conn):
    rows = queries.fetch_requests(
        statuses=["New"], priorities=["Urgent", "High"], channels=["Email"], conn=db_conn
    )
    for row in rows:
        assert row["status"] == "New"
        assert row["priority"] in {"Urgent", "High"}
        assert row["channel"] == "Email"


def test_multiple_values_in_one_filter_are_or(db_conn):
    rows = queries.fetch_requests(priorities=["Urgent", "Low"], conn=db_conn)
    assert {r["priority"] for r in rows} == {"Urgent", "Low"}


def test_empty_filter_list_means_no_filter_not_no_results(db_conn):
    """The UI sends [] when the manager clears a multiselect. That must show the
    whole queue, not an empty one."""
    everything = queries.fetch_requests(conn=db_conn)
    cleared = queries.fetch_requests(statuses=[], priorities=[], channels=[], conn=db_conn)
    assert len(cleared) == len(everything)


def test_limit_is_respected(db_conn):
    assert len(queries.fetch_requests(limit=5, conn=db_conn)) == 5


def test_unknown_filter_value_returns_nothing_rather_than_erroring(db_conn):
    assert queries.fetch_requests(statuses=["Nonexistent"], conn=db_conn) == []


@pytest.mark.parametrize(
    "payload",
    [
        "New'; DROP TABLE requests; --",
        "' OR '1'='1",
        "New') OR 1=1--",
        "'; UPDATE requests SET status='Resolved'; --",
    ],
)
def test_filter_values_are_parameterised_not_interpolated(db_conn, payload):
    """Each payload must be treated as an ordinary string that simply matches no
    row, and the table must be intact and unmodified afterwards."""
    rows = queries.fetch_requests(statuses=[payload], conn=db_conn)
    assert rows == []

    still_there = db_conn.execute("SELECT count(*) AS n FROM requests").fetchone()
    assert still_there["n"] >= 20

    unresolved = db_conn.execute(
        "SELECT count(*) AS n FROM requests WHERE status = 'New'"
    ).fetchone()
    assert unresolved["n"] >= 20, "an injected UPDATE would have changed these"


def test_fetch_request_by_id(db_conn, request_by_ref):
    seeded = request_by_ref("REQ-1002")
    assert queries.fetch_request(seeded["id"], conn=db_conn)["request_ref"] == "REQ-1002"


def test_fetch_request_returns_none_for_unknown_id(db_conn):
    assert queries.fetch_request(10**9, conn=db_conn) is None


def test_update_request_status(db_conn, request_by_ref):
    seeded = request_by_ref("REQ-1002")

    assert queries.update_request_status(seeded["id"], "In Progress", conn=db_conn) is True

    assert queries.fetch_request(seeded["id"], conn=db_conn)["status"] == "In Progress"


def test_update_request_status_reports_a_missing_row(db_conn):
    assert queries.update_request_status(10**9, "Resolved", conn=db_conn) is False


def test_queue_counts_sums_to_the_queue_size(db_conn):
    counts = queries.queue_counts(conn=db_conn)
    total = db_conn.execute("SELECT count(*) AS n FROM requests").fetchone()["n"]
    assert sum(counts.values()) == total


# --- search ----------------------------------------------------------------
#
# These pairs are matched with the deterministic tokeniser only — no LLM is
# involved anywhere in the suite. They are the floor: with llama3.1 parsing the
# request first, matching is better still.

KNOWN_MATCHES = [
    ("REQ-1002", "BIL-001", "duplicate charge"),
    ("REQ-1003", "ACC-001", "locked account"),
    ("REQ-1004", "HDW-002", "printer offline"),
    ("REQ-1005", "DAT-001", "stale dashboard"),
    ("REQ-1006", "HDW-003", "dock drives no external display"),
    ("REQ-1007", "ACC-002", "MFA device replaced"),
    ("REQ-1009", "BIL-004", "unexpected overage"),
    ("REQ-1012", "NET-004", "choppy VoIP audio"),
    ("REQ-1013", "BIL-002", "invoice never arrived"),
    ("REQ-1014", "ACC-005", "shared folder permission"),
    ("REQ-1015", "HDW-001", "laptop will not power on"),
    ("REQ-1016", "SFW-004", "mail client not syncing"),
    ("REQ-1017", "BIL-005", "refund not credited"),
    ("REQ-1021", "HDW-002", "printer, heavily misspelled"),
    ("REQ-1022", "SFW-003", "corrupt spreadsheet"),
]


def _search_for(request, conn):
    from app.agent.nodes import extract_terms

    text = f"{request['subject']}. {request['body']}"
    return queries.search_issues(text, extract_terms(text), conn=conn)


@pytest.mark.parametrize(
    ("ref", "expected_code", "description"),
    KNOWN_MATCHES,
    ids=[f"{ref}->{code}" for ref, code, _ in KNOWN_MATCHES],
)
def test_search_finds_the_right_article(db_conn, request_by_ref, ref, expected_code, description):
    results = _search_for(request_by_ref(ref), db_conn)

    assert results, f"no candidates at all for {ref}"
    assert (
        results[0]["issue_code"] == expected_code
    ), f"{ref} ({description}) matched {results[0]['issue_code']}, expected {expected_code}"


def test_search_returns_exactly_top_n_candidates(db_conn, request_by_ref):
    results = _search_for(request_by_ref("REQ-1002"), db_conn)
    assert len(results) == get_settings().search_top_n


def test_search_results_are_sorted_by_descending_score(db_conn, request_by_ref):
    results = _search_for(request_by_ref("REQ-1002"), db_conn)
    scores = [float(r["match_score"]) for r in results]
    assert scores == sorted(scores, reverse=True)


def test_top_n_can_be_overridden(db_conn, request_by_ref):
    request = request_by_ref("REQ-1002")
    from app.agent.nodes import extract_terms

    text = f"{request['subject']}. {request['body']}"
    assert len(queries.search_issues(text, extract_terms(text), top_n=5, conn=db_conn)) == 5


def test_every_candidate_carries_its_component_subscores(db_conn, request_by_ref):
    """The UI explains *why* something matched, which needs the breakdown."""
    for candidate in _search_for(request_by_ref("REQ-1002"), db_conn):
        for column in ("fts_score", "keyword_score", "trgm_score", "match_score"):
            assert candidate[column] is not None
            assert 0.0 <= float(candidate[column]) <= 1.0


@pytest.mark.parametrize("ref", ["REQ-1018", "REQ-1020"])
def test_no_match_and_spam_score_below_the_threshold(db_conn, request_by_ref, ref):
    """REQ-1018 has no article covering it and REQ-1020 is spam. Both must fall
    below MATCH_THRESHOLD so the graph escalates instead of inventing an answer."""
    results = _search_for(request_by_ref(ref), db_conn)
    top_score = float(results[0]["match_score"]) if results else 0.0
    assert (
        top_score < get_settings().match_threshold
    ), f"{ref} scored {top_score}, which would produce a confident but wrong match"


def test_the_ambiguous_request_scores_two_articles_closely(db_conn, request_by_ref):
    """REQ-1019 describes both a lockout and a missing reset email. The point is
    that the manager sees a near tie rather than false certainty."""
    results = _search_for(request_by_ref("REQ-1019"), db_conn)
    codes = [r["issue_code"] for r in results[:2]]
    assert set(codes) == {"ACC-001", "ACC-003"}

    top, second = float(results[0]["match_score"]), float(results[1]["match_score"])
    assert (top - second) / top < 0.25, "these two should be within 25% of each other"


def test_trigram_fallback_catches_misspelled_terms(db_conn):
    """The full-text signal tokenises straight past "printr" and "offlien"; only the
    fuzzy signal can rescue this."""
    misspelled = ["printr", "offlien", "documnets", "que"]

    results = queries.search_issues("printr offlien", misspelled, conn=db_conn)

    assert results[0]["issue_code"] == "HDW-002"
    assert float(results[0]["trgm_score"]) > 0, "the fuzzy signal did no work here"
    assert float(results[0]["trgm_score"]) > float(results[0]["fts_score"])


def test_search_handles_an_empty_query_without_raising(db_conn):
    results = queries.search_issues("", [], conn=db_conn)
    assert len(results) == get_settings().search_top_n
    assert all(float(r["match_score"]) == 0.0 for r in results)


@pytest.mark.parametrize("junk", ["!!! ??? ...", "   ", "a", "'; DROP TABLE issues_resolutions--"])
def test_search_survives_junk_input(db_conn, junk):
    """A tsquery built by naive string concatenation would break on every one of
    these. Each term goes through plainto_tsquery instead."""
    results = queries.search_issues(junk, [junk], conn=db_conn)
    assert isinstance(results, list)

    intact = db_conn.execute("SELECT count(*) AS n FROM issues_resolutions").fetchone()
    assert intact["n"] >= 25


def test_search_terms_are_case_insensitive(db_conn):
    lower = queries.search_issues("printer offline", ["printer", "offline"], conn=db_conn)
    upper = queries.search_issues("printer offline", ["PRINTER", "OFFLINE"], conn=db_conn)
    assert [r["issue_code"] for r in lower] == [r["issue_code"] for r in upper]


def test_fetch_issue_by_id(db_conn, issue_by_code):
    seeded = issue_by_code("NET-001")
    assert queries.fetch_issue(seeded["id"], conn=db_conn)["issue_code"] == "NET-001"


def test_fetch_issue_returns_none_for_unknown_id(db_conn):
    assert queries.fetch_issue(10**9, conn=db_conn) is None


def test_count_issues(db_conn):
    assert queries.count_issues(conn=db_conn) >= 25


# --- resolution log --------------------------------------------------------


def test_insert_resolution_log_writes_one_row_with_correct_foreign_keys(
    db_conn, request_by_ref, issue_by_code
):
    request = request_by_ref("REQ-1002")
    issue = issue_by_code("BIL-001")

    log_id = queries.insert_resolution_log(
        request_id=request["id"],
        matched_issue_id=issue["id"],
        match_score=0.235,
        proposed_resolution="Refund the second capture.",
        agent_confidence=0.9,
        processing_seconds=1.25,
        conn=db_conn,
    )

    rows = db_conn.execute(
        "SELECT * FROM resolution_log WHERE request_id = %s", (request["id"],)
    ).fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == log_id
    assert row["matched_issue_id"] == issue["id"]
    assert float(row["match_score"]) == pytest.approx(0.235)
    assert float(row["agent_confidence"]) == pytest.approx(0.9)
    assert row["manager_action"] == "Pending"


def test_insert_resolution_log_accepts_a_null_matched_issue(db_conn, request_by_ref):
    """Escalations have no matched article; the FK is nullable for exactly this."""
    request = request_by_ref("REQ-1018")

    log_id = queries.insert_resolution_log(
        request_id=request["id"],
        matched_issue_id=None,
        match_score=0.07,
        proposed_resolution="ESCALATION — no confident match.",
        agent_confidence=0.0,
        conn=db_conn,
    )

    row = db_conn.execute("SELECT * FROM resolution_log WHERE id = %s", (log_id,)).fetchone()
    assert row["matched_issue_id"] is None


def test_set_manager_action_records_the_verdict(db_conn, request_by_ref):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(
        request["id"], None, 0.2, "original text", 0.5, conn=db_conn
    )

    assert queries.set_manager_action(log_id, "Accepted", conn=db_conn) is True

    row = db_conn.execute("SELECT * FROM resolution_log WHERE id = %s", (log_id,)).fetchone()
    assert row["manager_action"] == "Accepted"
    assert row["proposed_resolution"] == "original text", "an Accept must not rewrite the text"


def test_set_manager_action_replaces_the_text_only_when_edited(db_conn, request_by_ref):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(
        request["id"], None, 0.2, "original text", 0.5, conn=db_conn
    )

    queries.set_manager_action(log_id, "Edited", "the manager's rewrite", conn=db_conn)

    row = db_conn.execute("SELECT * FROM resolution_log WHERE id = %s", (log_id,)).fetchone()
    assert row["proposed_resolution"] == "the manager's rewrite"


def test_set_manager_action_reports_a_missing_row(db_conn):
    assert queries.set_manager_action(10**9, "Accepted", conn=db_conn) is False


def test_fetch_logs_for_request_is_newest_first_and_joins_the_issue(
    db_conn, request_by_ref, issue_by_code
):
    request = request_by_ref("REQ-1002")
    issue = issue_by_code("BIL-001")
    queries.insert_resolution_log(request["id"], issue["id"], 0.2, "first", 0.5, conn=db_conn)
    queries.insert_resolution_log(request["id"], None, 0.1, "second", 0.2, conn=db_conn)

    rows = queries.fetch_logs_for_request(request["id"], conn=db_conn)

    assert len(rows) == 2
    assert [r["created_at"] for r in rows] == sorted([r["created_at"] for r in rows], reverse=True)
    joined = {r["proposed_resolution"]: r["issue_code"] for r in rows}
    assert joined["first"] == "BIL-001"
    assert joined["second"] is None, "a LEFT JOIN must survive a null matched_issue_id"
