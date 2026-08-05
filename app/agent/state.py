"""Typed state carried through the LangGraph run.

One TypedDict for the whole graph. Nodes return a partial dict of only the keys
they set; LangGraph merges it into the running state, so no node mutates what it
was handed and two concurrent runs cannot see each other's values.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class AgentState(TypedDict, total=False):
    # --- input, set by build_initial_state ---
    request_id: int
    request_ref: str
    subject: str
    body: str
    customer_name: str

    # --- parse_request ---
    problem_statement: str  # the core problem, in one or two sentences
    search_terms: list[str]  # candidate terms pulled out of the request
    parse_used_fallback: bool  # True when the LLM failed and the tokeniser stood in

    # --- search_knowledge_base ---
    candidates: list[dict[str, Any]]  # top-N issues, each with its sub-scores

    # --- rank_and_select ---
    matched_issue: dict[str, Any] | None
    match_score: float
    no_confident_match: bool

    # --- compose_resolution / escalate ---
    proposed_resolution: str
    agent_confidence: float
    reasoning: str  # plain-language explanation shown to the manager
    escalated: bool

    # --- log_result ---
    log_id: int | None
    processing_seconds: float

    # --- diagnostics ---
    # Reduced with operator.add: each node returns only its own entry and LangGraph
    # appends it, so the trace accumulates without any node reading and rewriting
    # the whole list (which is how one run leaks into another).
    visited_nodes: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]


def build_initial_state(request: dict[str, Any]) -> AgentState:
    """Seed a run from a `requests` row. Every downstream key gets a defined default
    so nodes never have to guess whether a predecessor ran."""
    return AgentState(
        request_id=request["id"],
        request_ref=request["request_ref"],
        subject=request.get("subject", "") or "",
        body=request.get("body", "") or "",
        customer_name=request.get("customer_name", "") or "",
        problem_statement="",
        search_terms=[],
        parse_used_fallback=False,
        candidates=[],
        matched_issue=None,
        match_score=0.0,
        no_confident_match=False,
        proposed_resolution="",
        agent_confidence=0.0,
        reasoning="",
        escalated=False,
        log_id=None,
        processing_seconds=0.0,
        visited_nodes=[],
        errors=[],
    )
