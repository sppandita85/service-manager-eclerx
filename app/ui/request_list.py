"""Left pane — the request queue.

Everything that makes a decision (formatting, truncation, badge selection, what a
filter means) is a pure function tested directly. render_* only issues st.* calls.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import streamlit as st

from app.db import queries
from app.db.models import CHANNELS, PRIORITIES, STATUSES

# Ordered for display — frozensets have no meaningful order, and a filter whose
# options jump around between reruns is unusable.
STATUS_ORDER = ["New", "In Progress", "Resolved", "Escalated"]
PRIORITY_ORDER = ["Urgent", "High", "Medium", "Low"]
CHANNEL_ORDER = ["Email", "Portal", "Phone", "Chat"]

PRIORITY_BADGE = {
    "Urgent": "🔴 Urgent",
    "High": "🟠 High",
    "Medium": "🟡 Medium",
    "Low": "⚪ Low",
}
STATUS_BADGE = {
    "New": "🆕 New",
    "In Progress": "🔄 In Progress",
    "Resolved": "✅ Resolved",
    "Escalated": "⚠️ Escalated",
}


def _check_order(order: list[str], allowed: frozenset[str], label: str) -> list[str]:
    """Fail loudly at import if a display list drifts from the DB CHECK constraint."""
    if set(order) != set(allowed):
        raise RuntimeError(f"{label} display order {order} does not match the schema {allowed}")
    return order


_check_order(STATUS_ORDER, STATUSES, "status")
_check_order(PRIORITY_ORDER, PRIORITIES, "priority")
_check_order(CHANNEL_ORDER, CHANNELS, "channel")


def relative_time(moment: datetime | None, now: datetime | None = None) -> str:
    """Human-readable age, e.g. "35m ago". `now` is injectable so tests are not
    racing the clock."""
    if moment is None:
        return "unknown"
    now = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    seconds = (now - moment).total_seconds()

    if seconds < 0:
        return "just now"
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    if seconds < 604800:
        return f"{int(seconds // 86400)}d ago"
    return moment.strftime("%d %b %Y")


def truncate(text: str | None, limit: int = 48) -> str:
    """Shorten for the queue line, breaking on a word boundary where possible."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return (cut or text[:limit]).rstrip(" ,.;:") + "…"


def priority_badge(priority: str) -> str:
    return PRIORITY_BADGE.get(priority, f"• {priority}")


def status_badge(status: str) -> str:
    return STATUS_BADGE.get(status, f"• {status}")


def format_queue_line(request: dict[str, Any], now: datetime | None = None) -> str:
    """The single label shown on a queue button."""
    return (
        f"{request['request_ref']} · {request['customer_name']}\n\n"
        f"{truncate(request.get('subject'), 44)}\n\n"
        f"{priority_badge(request['priority'])} · {status_badge(request['status'])} · "
        f"{relative_time(request.get('received_at'), now)}"
    )


def apply_filters(
    statuses: list[str] | None,
    priorities: list[str] | None,
    channels: list[str] | None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Fetch the queue for the current filter selection.

    A cleared multiselect (empty list) means "no filter" — see queries._as_array.
    """
    return queries.fetch_requests(
        statuses=statuses or None,
        priorities=priorities or None,
        channels=channels or None,
        limit=limit,
    )


def render_filters() -> tuple[list[str], list[str], list[str]]:
    st.caption("Filters")
    statuses = st.multiselect("Status", STATUS_ORDER, default=[], key="f_status")
    col_a, col_b = st.columns(2)
    with col_a:
        priorities = st.multiselect("Priority", PRIORITY_ORDER, default=[], key="f_priority")
    with col_b:
        channels = st.multiselect("Channel", CHANNEL_ORDER, default=[], key="f_channel")
    return statuses, priorities, channels


def render(selected_id: int | None) -> int | None:
    """Draw the queue and return the selected request id."""
    st.subheader("Request Queue")

    statuses, priorities, channels = render_filters()
    requests = apply_filters(statuses, priorities, channels)

    counts = queries.queue_counts()
    st.caption(
        f"{len(requests)} shown · "
        + " · ".join(f"{k} {counts.get(k, 0)}" for k in STATUS_ORDER if counts.get(k))
    )
    st.divider()

    if not requests:
        st.info("No requests match these filters.")
        return selected_id

    now = datetime.now(UTC)
    with st.container(height=620):
        for request in requests:
            is_selected = request["id"] == selected_id
            if st.button(
                format_queue_line(request, now),
                key=f"req_{request['id']}",
                use_container_width=True,
                type="primary" if is_selected else "secondary",
            ):
                selected_id = request["id"]
                st.session_state["selected_request_id"] = selected_id
                st.rerun()

    return selected_id
