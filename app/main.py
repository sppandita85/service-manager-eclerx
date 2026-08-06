"""Streamlit entrypoint — Service Support Manager.

Run with:  streamlit run app/main.py
"""

from __future__ import annotations

import time

import streamlit as st

from app.agent.graph import run_agent
from app.config import get_settings
from app.db import queries
from app.db.connection import DatabaseUnavailable
from app.ui import request_detail, request_list, resolution_panel, sent_emails

st.set_page_config(
    page_title="Service Support Manager — eClerx",
    page_icon="🛠️",
    layout="wide",
)


def agent_state_key(request_id: int) -> str:
    """Agent output is cached per request in session state, so switching between
    requests and back does not silently re-run the model."""
    return f"agent_state_{request_id}"


def main() -> None:
    settings = get_settings()

    st.title("🛠️ Service Support Manager")
    st.caption(
        f"Knowledge-base triage · {settings.database_name} · {settings.ollama_model} "
        f"· match threshold {settings.match_threshold:.2f}"
    )

    try:
        queries.count_issues()
    except DatabaseUnavailable as exc:
        st.error(str(exc))
        st.stop()

    tab_queue, tab_sent = st.tabs(["📋 Request Queue", "📧 Sent Emails"])

    with tab_queue:
        left, right = st.columns([1, 2], gap="large")

        with left:
            selected_id = request_list.render(st.session_state.get("selected_request_id"))

        with right:
            request = queries.fetch_request(selected_id) if selected_id else None
            process_pressed = request_detail.render(request)

            if request is not None:
                key = agent_state_key(request["id"])

                if process_pressed:
                    started = time.monotonic()
                    with st.spinner(f"Agent running against {settings.ollama_model}…"):
                        st.session_state[key] = run_agent(request)
                    st.caption(f"Completed in {time.monotonic() - started:.1f}s")

                resolution_panel.render(st.session_state.get(key), request)

                history = queries.fetch_logs_for_request(request["id"])
                if history:
                    with st.expander(f"Previous agent runs ({len(history)})"):
                        for row in history:
                            st.markdown(
                                f"`{row['created_at']:%d %b %H:%M}` — "
                                f"{row['issue_code'] or 'no match'} · "
                                f"score {resolution_panel.format_score(row['match_score'])} · "
                                f"**{row['manager_action']}**"
                            )

    with tab_sent:
        sent_emails.render()


if __name__ == "__main__":
    main()
