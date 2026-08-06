"""Right pane — the full request, and the button that triggers the agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import streamlit as st

from app.ui.request_list import priority_badge, relative_time, status_badge


def format_received(moment: datetime | None) -> str:
    if moment is None:
        return "unknown"
    return moment.strftime("%d %b %Y, %H:%M %Z").strip()


def header_metrics(request: dict[str, Any]) -> list[tuple[str, str]]:
    """The metric strip above the message body, as (label, value) pairs."""
    return [
        ("Priority", priority_badge(request["priority"])),
        ("Status", status_badge(request["status"])),
        ("Channel", request["channel"]),
        ("Received", relative_time(request.get("received_at"))),
    ]


def render(request: dict[str, Any] | None) -> bool:
    """Draw the detail pane. Returns True when the manager pressed Process."""
    if request is None:
        st.subheader("Request Detail")
        st.info("Select a request from the queue on the left.")
        return False

    st.subheader(f"{request['request_ref']} — {request['subject']}")
    st.caption(
        f"{request['customer_name']} · {request['customer_email']} · "
        f"{format_received(request.get('received_at'))}"
    )

    columns = st.columns(4)
    for column, (label, value) in zip(columns, header_metrics(request), strict=True):
        with column:
            st.markdown(f"**{label}**  \n{value}")

    st.divider()
    st.markdown("**Message**")
    st.markdown(
        f"<div style='background:rgba(128,128,128,0.08);padding:1rem;"
        f"border-radius:0.5rem;white-space:pre-wrap'>{request['body']}</div>",
        unsafe_allow_html=True,
    )
    st.write("")

    return st.button(
        "⚙️  Process Request",
        type="primary",
        use_container_width=True,
        key=f"process_{request['id']}",
    )
