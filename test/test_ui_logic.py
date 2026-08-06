"""The pure logic behind the Streamlit panes.

The render_* functions only issue st.* calls and cannot run outside a script-run
context; every decision they depend on lives in the functions tested here.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db import queries
from app.db.models import CHANNELS, PRIORITIES, STATUSES
from app.ui import request_detail, request_list, resolution_panel, sent_emails

NOW = datetime(2026, 8, 5, 12, 0, tzinfo=UTC)


# --- relative_time ---------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (timedelta(seconds=5), "just now"),
        (timedelta(seconds=59), "just now"),
        (timedelta(minutes=1), "1m ago"),
        (timedelta(minutes=35), "35m ago"),
        (timedelta(minutes=59), "59m ago"),
        (timedelta(hours=1), "1h ago"),
        (timedelta(hours=23), "23h ago"),
        (timedelta(days=1), "1d ago"),
        (timedelta(days=6), "6d ago"),
    ],
)
def test_relative_time_buckets(delta, expected):
    assert request_list.relative_time(NOW - delta, NOW) == expected


@pytest.mark.unit
def test_relative_time_falls_back_to_a_date_beyond_a_week():
    assert request_list.relative_time(NOW - timedelta(days=30), NOW) == "06 Jul 2026"


@pytest.mark.unit
def test_relative_time_handles_none():
    assert request_list.relative_time(None, NOW) == "unknown"


@pytest.mark.unit
def test_relative_time_handles_a_naive_datetime():
    """Rows always come back tz-aware, but a naive value must not raise."""
    naive = datetime(2026, 8, 5, 11, 25)
    assert request_list.relative_time(naive, NOW) == "35m ago"


@pytest.mark.unit
def test_relative_time_does_not_report_a_negative_age():
    assert request_list.relative_time(NOW + timedelta(hours=1), NOW) == "just now"


# --- truncate --------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("short", 20, "short"),
        ("exactly ten", 11, "exactly ten"),
        ("the quick brown fox jumps", 15, "the quick…"),
        ("  padded  ", 20, "padded"),
        ("", 10, ""),
        (None, 10, ""),
    ],
)
def test_truncate(text, limit, expected):
    assert request_list.truncate(text, limit) == expected


@pytest.mark.unit
def test_truncate_handles_a_single_unbroken_word():
    assert request_list.truncate("a" * 100, 10) == "a" * 10 + "…"


@pytest.mark.unit
def test_truncate_never_exceeds_the_limit_by_more_than_the_ellipsis():
    text = "the quick brown fox jumps over the lazy dog"
    for limit in range(5, 40):
        assert len(request_list.truncate(text, limit)) <= limit + 1


# --- badges ----------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("priority", sorted(PRIORITIES))
def test_every_schema_priority_has_a_badge(priority):
    badge = request_list.priority_badge(priority)
    assert priority in badge
    assert badge != priority, "the badge should add a marker"


@pytest.mark.unit
@pytest.mark.parametrize("status", sorted(STATUSES))
def test_every_schema_status_has_a_badge(status):
    badge = request_list.status_badge(status)
    assert status in badge
    assert badge != status


@pytest.mark.unit
def test_unknown_badge_values_degrade_rather_than_raise():
    assert "Nonsense" in request_list.priority_badge("Nonsense")
    assert "Nonsense" in request_list.status_badge("Nonsense")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("order", "allowed"),
    [
        (request_list.STATUS_ORDER, STATUSES),
        (request_list.PRIORITY_ORDER, PRIORITIES),
        (request_list.CHANNEL_ORDER, CHANNELS),
    ],
)
def test_filter_options_match_the_schema_exactly(order, allowed):
    """A filter offering a value the CHECK constraint rejects would silently return
    nothing; one missing a value would hide requests."""
    assert set(order) == set(allowed)
    assert len(order) == len(set(order))


# --- queue line ------------------------------------------------------------


@pytest.mark.unit
def test_format_queue_line_contains_every_field_the_manager_scans_for():
    request = {
        "request_ref": "REQ-1002",
        "customer_name": "Daniel Okafor",
        "subject": "Charged twice in March and nobody has replied to me yet",
        "priority": "High",
        "status": "New",
        "received_at": NOW - timedelta(minutes=35),
    }

    line = request_list.format_queue_line(request, NOW)

    assert "REQ-1002" in line
    assert "Daniel Okafor" in line
    assert "Charged twice" in line
    assert "High" in line
    assert "New" in line
    assert "35m ago" in line


@pytest.mark.unit
def test_format_queue_line_truncates_a_long_subject():
    request = {
        "request_ref": "REQ-1",
        "customer_name": "A",
        "subject": "x" * 200,
        "priority": "Low",
        "status": "New",
        "received_at": NOW,
    }
    assert "…" in request_list.format_queue_line(request, NOW)


# --- filters ---------------------------------------------------------------


@pytest.mark.db
def test_apply_filters_treats_empty_selections_as_unfiltered(clean_slate):
    everything = request_list.apply_filters(None, None, None)
    cleared = request_list.apply_filters([], [], [])
    assert len(cleared) == len(everything) >= 20


@pytest.mark.db
def test_apply_filters_narrows_the_queue(clean_slate):
    urgent = request_list.apply_filters(None, ["Urgent"], None)
    assert urgent
    assert {r["priority"] for r in urgent} == {"Urgent"}


# --- request detail --------------------------------------------------------


@pytest.mark.unit
def test_header_metrics_cover_the_four_facets():
    request = {
        "priority": "Urgent",
        "status": "New",
        "channel": "Phone",
        "received_at": NOW - timedelta(hours=2),
    }
    labels = [label for label, _ in request_detail.header_metrics(request)]
    assert labels == ["Priority", "Status", "Channel", "Received"]


@pytest.mark.unit
def test_format_received_handles_none():
    assert request_detail.format_received(None) == "unknown"


@pytest.mark.unit
def test_format_received_renders_a_readable_timestamp():
    assert "05 Aug 2026" in request_detail.format_received(NOW)


# --- resolution panel ------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("accept", ("Accepted", "Resolved")),
        ("edit", ("Edited", "Resolved")),
        ("reject", ("Rejected", "In Progress")),
        ("escalate", ("Rejected", "Escalated")),
    ],
)
def test_resolve_action_mapping(key, expected):
    assert resolution_panel.resolve_action(key) == expected


@pytest.mark.unit
def test_resolve_action_rejects_an_unknown_key():
    with pytest.raises(ValueError, match="Unknown manager action"):
        resolution_panel.resolve_action("maybe")


@pytest.mark.unit
def test_every_mapped_action_is_valid_against_the_schema():
    from app.db.models import MANAGER_ACTIONS as ALLOWED_ACTIONS

    for action, status in resolution_panel.MANAGER_ACTIONS.values():
        assert action in ALLOWED_ACTIONS
        assert status in STATUSES


@pytest.mark.unit
@pytest.mark.parametrize(
    ("confidence", "expected"),
    [
        (1.0, "High"),
        (0.8, "High"),
        (0.79, "Moderate"),
        (0.55, "Moderate"),
        (0.54, "Low"),
        (0.01, "Low"),
        (0.0, "None"),
    ],
)
def test_confidence_label(confidence, expected):
    assert resolution_panel.confidence_label(confidence) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    # 0.2345 is deliberately absent: the nearest double is just under the midpoint,
    # so it formats as 0.234 and would only ever test float representation.
    [(0.2378, "0.238"), (0.25, "0.250"), (1, "1.000"), ("0.5", "0.500"), (None, "—"), ("abc", "—")],
)
def test_format_score(value, expected):
    assert resolution_panel.format_score(value) == expected


# --- manager actions, end to end through the database ----------------------


@pytest.mark.db
@pytest.mark.parametrize(
    ("action_key", "expected_action", "expected_status"),
    [
        ("accept", "Accepted", "Resolved"),
        ("edit", "Edited", "Resolved"),
        ("reject", "Rejected", "In Progress"),
        ("escalate", "Rejected", "Escalated"),
    ],
)
def test_apply_manager_action_writes_both_the_log_and_the_status(
    clean_slate, request_by_ref, action_key, expected_action, expected_status
):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(request["id"], None, 0.2, "draft", 0.5)

    action, status = resolution_panel.apply_manager_action(action_key, log_id, request["id"])

    assert (action, status) == (expected_action, expected_status)
    assert queries.fetch_logs_for_request(request["id"])[0]["manager_action"] == expected_action
    assert queries.fetch_request(request["id"])["status"] == expected_status


@pytest.mark.db
def test_edit_and_accept_saves_the_managers_text(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(request["id"], None, 0.2, "the agent's draft", 0.5)

    resolution_panel.apply_manager_action("edit", log_id, request["id"], "the manager's rewrite")

    assert (
        queries.fetch_logs_for_request(request["id"])[0]["proposed_resolution"]
        == "the manager's rewrite"
    )


@pytest.mark.db
def test_an_escalation_with_no_log_row_still_moves_the_request(clean_slate, request_by_ref):
    """The manager can escalate a request that was never processed by the agent."""
    request = request_by_ref("REQ-1018")

    resolution_panel.apply_manager_action("escalate", None, request["id"])

    assert queries.fetch_request(request["id"])["status"] == "Escalated"


# --- sent emails -------------------------------------------------------


@pytest.mark.unit
def test_format_email_summary_contains_the_fields_a_manager_scans_for():
    email = {
        "request_ref": "REQ-1002",
        "recipient_name": "Daniel Okafor",
        "subject": "Re: Charged twice in March and nobody has replied",
        "sent_at": NOW - timedelta(minutes=35),
    }

    line = sent_emails.format_email_summary(email, NOW)

    assert "REQ-1002" in line
    assert "Daniel Okafor" in line
    assert "Re: Charged twice" in line
    assert "35m ago" in line


@pytest.mark.db
@pytest.mark.parametrize("action_key", ["accept", "edit"])
def test_accepting_a_resolution_logs_a_sent_email(clean_slate, request_by_ref, action_key):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(request["id"], None, 0.2, "the agent's draft", 0.5)

    resolution_panel.apply_manager_action(action_key, log_id, request["id"], None)

    sent = queries.fetch_sent_emails_for_request(request["id"])
    assert len(sent) == 1
    assert sent[0]["recipient_email"] == request["customer_email"]
    assert sent[0]["recipient_name"] == request["customer_name"]
    assert sent[0]["subject"] == f"Re: {request['subject']}"
    assert sent[0]["body"] == "the agent's draft"


@pytest.mark.db
def test_editing_before_accepting_sends_the_edited_text(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(request["id"], None, 0.2, "the agent's draft", 0.5)

    resolution_panel.apply_manager_action("edit", log_id, request["id"], "the manager's rewrite")

    sent = queries.fetch_sent_emails_for_request(request["id"])
    assert sent[0]["body"] == "the manager's rewrite"


@pytest.mark.db
@pytest.mark.parametrize("action_key", ["reject", "escalate"])
def test_reject_and_escalate_do_not_send_an_email(clean_slate, request_by_ref, action_key):
    request = request_by_ref("REQ-1002")
    log_id = queries.insert_resolution_log(request["id"], None, 0.2, "the agent's draft", 0.5)

    resolution_panel.apply_manager_action(action_key, log_id, request["id"])

    assert queries.fetch_sent_emails_for_request(request["id"]) == []


@pytest.mark.db
def test_accepting_with_no_log_row_does_not_crash_and_sends_nothing(clean_slate, request_by_ref):
    """The manager can Accept a request that was never processed by the agent —
    apply_manager_action must not raise just because there is no log to read back."""
    request = request_by_ref("REQ-1002")

    resolution_panel.apply_manager_action("accept", None, request["id"])

    assert queries.fetch_sent_emails_for_request(request["id"]) == []


@pytest.mark.db
def test_accepting_with_a_log_id_that_no_longer_exists_does_not_crash(clean_slate, request_by_ref):
    """log_id comes from cached session state; a stale id must not raise."""
    request = request_by_ref("REQ-1002")

    resolution_panel.apply_manager_action("accept", 10**9, request["id"])

    assert queries.fetch_sent_emails_for_request(request["id"]) == []
