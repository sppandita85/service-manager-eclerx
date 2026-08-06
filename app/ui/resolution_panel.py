"""The agent's proposal, and the manager's verdict on it."""

from __future__ import annotations

from typing import Any

import streamlit as st

from app.agent.state import AgentState
from app.db import queries

# What each button does to the audit row and to the request.
#
# resolution_log.manager_action is constrained to Accepted/Rejected/Edited/Pending,
# so "Escalate" records Rejected — the agent's proposal was not used — while the
# request itself moves to Escalated. Keeping the two columns distinct is the point:
# one records the verdict on the agent, the other the state of the work.
MANAGER_ACTIONS: dict[str, tuple[str, str]] = {
    "accept": ("Accepted", "Resolved"),
    "edit": ("Edited", "Resolved"),
    "reject": ("Rejected", "In Progress"),
    "escalate": ("Rejected", "Escalated"),
}


def resolve_action(action_key: str) -> tuple[str, str]:
    """(manager_action, new_request_status) for a button. Raises on an unknown key
    rather than silently writing a wrong audit row."""
    try:
        return MANAGER_ACTIONS[action_key]
    except KeyError:
        raise ValueError(f"Unknown manager action: {action_key!r}") from None


def confidence_label(confidence: float) -> str:
    """Bucket the confidence so the manager reads a judgement, not a decimal."""
    if confidence >= 0.8:
        return "High"
    if confidence >= 0.55:
        return "Moderate"
    if confidence > 0.0:
        return "Low"
    return "None"


def format_score(value: Any) -> str:
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return "—"


def apply_manager_action(
    action_key: str,
    log_id: int | None,
    request_id: int,
    edited_text: str | None = None,
) -> tuple[str, str]:
    """Record the verdict and move the request. Returns what was written.

    Both writes go through queries so all SQL stays in one module, and both happen
    together — an audit row saying Accepted next to a request still marked New is
    worse than either write failing.
    """
    manager_action, new_status = resolve_action(action_key)
    if log_id is not None:
        queries.set_manager_action(log_id, manager_action, edited_text)
    queries.update_request_status(request_id, new_status)

    if action_key in {"accept", "edit"} and log_id is not None:
        _log_sent_email(log_id, request_id)

    return manager_action, new_status


def _log_sent_email(log_id: int, request_id: int) -> int | None:
    """Record the accepted resolution as an email to the customer.

    No real delivery — the app runs fully offline. Reads the resolution text back
    from resolution_log rather than taking it as a parameter, because
    set_manager_action just wrote the final text there (edited or not) via its own
    COALESCE — reading it back is the single source of truth instead of
    duplicating that "was it edited" branch here.
    """
    request = queries.fetch_request(request_id)
    log_row = queries.fetch_resolution_log(log_id)
    if request is None or log_row is None:
        return None

    return queries.insert_sent_email(
        request_id=request_id,
        resolution_log_id=log_id,
        recipient_name=request["customer_name"],
        recipient_email=request["customer_email"],
        subject=f"Re: {request['subject']}",
        body=log_row["proposed_resolution"],
    )


def render(state: AgentState | None, request: dict[str, Any]) -> None:
    """Draw the resolution panel for a completed agent run."""
    if state is None:
        return

    st.divider()
    escalated = bool(state.get("escalated"))
    issue = state.get("matched_issue")

    if escalated:
        st.warning("**Escalated** — no knowledge base article matched confidently.")
    else:
        st.success(f"**Matched {issue['issue_code']}** — {issue['issue_title']}")

    cols = st.columns(4)
    cols[0].metric("Match score", format_score(state.get("match_score")))
    cols[1].metric(
        "Confidence",
        confidence_label(float(state.get("agent_confidence") or 0)),
        delta=f"{float(state.get('agent_confidence') or 0):.2f}",
        delta_color="off",
    )
    cols[2].metric("Category", issue["category"] if issue else "—")
    cols[3].metric("Elapsed", f"{float(state.get('processing_seconds') or 0):.1f}s")

    st.markdown("**Why this matched**")
    st.caption(state.get("reasoning", ""))

    if state.get("errors"):
        for message in state["errors"]:
            st.caption(f"⚠️ {message}")

    label = "Escalation note" if escalated else "Proposed resolution"
    st.markdown(f"**{label}**")
    edited = st.text_area(
        label,
        value=state.get("proposed_resolution", ""),
        height=300,
        key=f"resolution_{request['id']}",
        label_visibility="collapsed",
    )

    with st.expander("Candidates considered"):
        for candidate in state.get("candidates") or []:
            st.markdown(
                f"`{candidate['issue_code']}` **{candidate['issue_title']}** — "
                f"score {format_score(candidate.get('match_score'))} "
                f"(text {format_score(candidate.get('fts_score'))}, "
                f"keywords {format_score(candidate.get('keyword_score'))}, "
                f"fuzzy {format_score(candidate.get('trgm_score'))})"
            )

    st.markdown("**Manager decision**")
    button_cols = st.columns(4)
    original = state.get("proposed_resolution", "")
    pressed: str | None = None

    if button_cols[0].button("✅ Accept", use_container_width=True, disabled=escalated):
        pressed = "accept"
    if button_cols[1].button("✏️ Edit & Accept", use_container_width=True, disabled=escalated):
        pressed = "edit"
    if button_cols[2].button("❌ Reject", use_container_width=True):
        pressed = "reject"
    if button_cols[3].button("⚠️ Escalate", use_container_width=True):
        pressed = "escalate"

    if pressed:
        text = edited if pressed == "edit" and edited != original else None
        manager_action, new_status = apply_manager_action(
            pressed, state.get("log_id"), request["id"], text
        )
        st.session_state.pop(f"agent_state_{request['id']}", None)
        st.toast(f"{manager_action} — request moved to {new_status}")
        st.rerun()
