"""Sent Emails tab — audit of every resolution recorded as sent to a customer.

No real delivery happens anywhere in this app — it runs fully offline, per the
project's constraint of no external API calls. app.ui.resolution_panel logs a row
here the moment a manager Accepts or Edits & Accepts a resolution. This view is
read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import streamlit as st

from app.db import queries
from app.ui.request_list import relative_time, truncate


def format_email_summary(email: dict[str, Any], now: datetime | None = None) -> str:
    """The one-line label shown on the collapsed row."""
    return (
        f"{email['request_ref']} · {email['recipient_name']} — "
        f"{truncate(email['subject'], 50)} · {relative_time(email.get('sent_at'), now)}"
    )


def render() -> None:
    st.subheader("Sent Emails")
    st.caption(
        "Every resolution recorded as sent to a customer. No real delivery happens "
        "here — this app runs fully offline."
    )

    emails = queries.fetch_sent_emails()
    st.caption(f"{len(emails)} sent")
    st.divider()

    if not emails:
        st.info("No emails have been sent yet. Accept a resolution to send one.")
        return

    for email in emails:
        with st.expander(format_email_summary(email)):
            st.markdown(f"**To:** {email['recipient_name']} <{email['recipient_email']}>")
            st.markdown(f"**Subject:** {email['subject']}")
            st.markdown(f"**Sent:** {email['sent_at']:%d %b %Y, %H:%M}")
            st.divider()
            st.markdown(email["body"])
