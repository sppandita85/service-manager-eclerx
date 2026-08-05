"""The compiled graph: routing, ordering, isolation, and end-to-end behaviour.

Every run here injects a fake LLM, so the graph is exercised without Ollama.
"""

from __future__ import annotations

import pytest
from fakes import BrokenLLM, FakeLLM

from app.agent.graph import build_graph, run_agent
from app.agent.state import build_initial_state
from app.config import get_settings
from app.db import queries

HAPPY_PATH = [
    "parse_request",
    "search_knowledge_base",
    "rank_and_select",
    "compose_resolution",
    "log_result",
]
ESCALATION_PATH = [
    "parse_request",
    "search_knowledge_base",
    "rank_and_select",
    "escalate",
    "log_result",
]


@pytest.mark.db
def test_happy_path_visits_every_node_in_order(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1004")  # "Nothing is printing" -> HDW-002
    llm = FakeLLM(
        json_response={
            "problem_statement": "The network printer is offline and jobs sit in the queue.",
            "search_terms": ["printer", "offline", "queue", "spooler", "printing"],
        }
    )

    state = run_agent(request, llm=llm)

    assert state["visited_nodes"] == HAPPY_PATH
    assert state["escalated"] is False
    assert state["matched_issue"]["issue_code"] == "HDW-002"
    assert state["proposed_resolution"]
    assert state["agent_confidence"] > 0
    assert state["log_id"] is not None


@pytest.mark.db
def test_escalation_path_never_reaches_compose_resolution(clean_slate, request_by_ref):
    """REQ-1018 is the contract question no article covers."""
    request = request_by_ref("REQ-1018")
    llm = FakeLLM(
        json_response={
            "problem_statement": "The customer asks about contract renewal notice periods.",
            "search_terms": ["contract", "renewal", "notice", "seats", "discount"],
        }
    )

    state = run_agent(request, llm=llm)

    assert state["visited_nodes"] == ESCALATION_PATH
    assert "compose_resolution" not in state["visited_nodes"]
    assert state["escalated"] is True
    assert state["matched_issue"] is None
    assert state["agent_confidence"] == 0.0
    assert "ESCALATION" in state["proposed_resolution"]


@pytest.mark.db
def test_spam_escalates(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1020")
    llm = FakeLLM(
        json_response={
            "problem_statement": "Unsolicited prize notification, likely phishing.",
            "search_terms": ["prize", "winner", "promotional", "draw", "claim"],
        }
    )

    state = run_agent(request, llm=llm)

    assert state["escalated"] is True
    assert "escalate" in state["visited_nodes"]


@pytest.mark.db
def test_the_run_writes_exactly_one_log_row(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1004")

    state = run_agent(request, llm=FakeLLM())

    rows = queries.fetch_logs_for_request(request["id"])
    assert len(rows) == 1
    assert rows[0]["id"] == state["log_id"]
    assert rows[0]["manager_action"] == "Pending"
    assert float(rows[0]["processing_seconds"]) >= 0


@pytest.mark.db
@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("", ""),
        ("   ", "   "),
        ("Help", ""),
        ("", "?????"),
        ("x" * 500, "y" * 5000),
    ],
    ids=["both-empty", "whitespace", "no-body", "punctuation-only", "very-long"],
)
def test_malformed_requests_do_not_crash_the_graph(clean_slate, request_by_ref, subject, body):
    request = dict(request_by_ref("REQ-1004")) | {"subject": subject, "body": body}

    state = run_agent(request, llm=FakeLLM())

    assert state["log_id"] is not None, "even a malformed request must be audited"
    assert state["visited_nodes"][0] == "parse_request"
    assert state["visited_nodes"][-1] == "log_result"


@pytest.mark.db
def test_the_graph_completes_with_ollama_unreachable(clean_slate, request_by_ref):
    """A stopped container must degrade the answer, not fail the request."""
    request = request_by_ref("REQ-1004")

    state = run_agent(request, llm=BrokenLLM())

    assert state["visited_nodes"] == HAPPY_PATH
    assert state["parse_used_fallback"] is True
    assert state["matched_issue"]["issue_code"] == "HDW-002"
    # With no model to rephrase, the stored steps are sent as they are.
    assert state["proposed_resolution"] == state["matched_issue"]["resolution_steps"]
    assert state["errors"]


@pytest.mark.db
def test_state_does_not_leak_between_independent_runs(clean_slate, request_by_ref):
    """visited_nodes and errors use operator.add reducers. If any node rewrote the
    whole list instead of appending its own entry, the second run would inherit the
    first run's trace."""
    printer = request_by_ref("REQ-1004")
    contract = request_by_ref("REQ-1018")
    contract_llm = FakeLLM(
        json_response={
            "problem_statement": "The customer asks about contract renewal notice periods.",
            "search_terms": ["contract", "renewal", "notice", "seats", "discount"],
        }
    )

    first = run_agent(printer, llm=FakeLLM())
    second = run_agent(contract, llm=contract_llm)
    third = run_agent(printer, llm=FakeLLM())

    assert first["visited_nodes"] == HAPPY_PATH
    assert second["visited_nodes"] == ESCALATION_PATH
    assert third["visited_nodes"] == HAPPY_PATH
    assert second["matched_issue"] is None
    assert third["matched_issue"] is not None
    assert first["candidates"] is not third["candidates"]


@pytest.mark.db
def test_running_the_same_request_twice_produces_two_audit_rows(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1004")

    run_agent(request, llm=FakeLLM())
    run_agent(request, llm=FakeLLM())

    assert len(queries.fetch_logs_for_request(request["id"])) == 2


@pytest.mark.db
def test_the_initial_state_is_not_mutated_by_the_run(clean_slate, request_by_ref):
    request = request_by_ref("REQ-1004")
    initial = build_initial_state(request)
    snapshot = {k: (list(v) if isinstance(v, list) else v) for k, v in initial.items()}

    build_graph(llm=FakeLLM()).invoke(initial)

    assert initial == snapshot


@pytest.mark.unit
def test_build_graph_exposes_the_expected_nodes():
    compiled = build_graph(llm=FakeLLM())
    nodes = set(compiled.get_graph().nodes)
    assert {
        "parse_request",
        "search_knowledge_base",
        "rank_and_select",
        "compose_resolution",
        "escalate",
        "log_result",
    } <= nodes


@pytest.mark.db
def test_processing_seconds_covers_the_whole_run(clean_slate, request_by_ref):
    state = run_agent(request_by_ref("REQ-1004"), llm=FakeLLM())
    assert state["processing_seconds"] > 0


@pytest.mark.db
def test_candidates_are_capped_at_the_configured_top_n(clean_slate, request_by_ref):
    state = run_agent(request_by_ref("REQ-1004"), llm=FakeLLM())
    assert len(state["candidates"]) == get_settings().search_top_n
