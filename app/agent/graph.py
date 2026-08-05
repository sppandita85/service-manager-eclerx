"""LangGraph definition and the entry point the UI calls.

    parse_request → search_knowledge_base → rank_and_select ─┬→ compose_resolution ─┐
                                                             │                      ├→ log_result → END
                                                             └→ escalate ───────────┘

The only branch is after ranking: a top score below MATCH_THRESHOLD routes to
escalate, which produces a handover note, and never reaches compose_resolution.
"""

from __future__ import annotations

import time
from functools import partial
from typing import Any

from langgraph.graph import END, StateGraph

from app.agent import nodes
from app.agent.llm import LLMClient
from app.agent.state import AgentState, build_initial_state


def build_graph(llm: LLMClient | None = None, started_at: float | None = None):
    """Compile the graph.

    `llm` is injected rather than constructed inside the nodes so the suite can run
    the whole graph against a fake with no Ollama and no network. Passing None means
    each node builds the real client on demand.
    """
    graph = StateGraph(AgentState)

    graph.add_node("parse_request", partial(nodes.parse_request, llm=llm))
    graph.add_node("search_knowledge_base", nodes.search_knowledge_base)
    graph.add_node("rank_and_select", nodes.rank_and_select)
    graph.add_node("compose_resolution", partial(nodes.compose_resolution, llm=llm))
    graph.add_node("escalate", nodes.escalate)
    graph.add_node("log_result", partial(nodes.log_result, started_at=started_at))

    graph.set_entry_point("parse_request")
    graph.add_edge("parse_request", "search_knowledge_base")
    graph.add_edge("search_knowledge_base", "rank_and_select")
    graph.add_conditional_edges(
        "rank_and_select",
        nodes.route_after_ranking,
        {"compose_resolution": "compose_resolution", "escalate": "escalate"},
    )
    graph.add_edge("compose_resolution", "log_result")
    graph.add_edge("escalate", "log_result")
    graph.add_edge("log_result", END)

    return graph.compile()


def run_agent(request: dict[str, Any], llm: LLMClient | None = None) -> AgentState:
    """Process one request end to end and return the final state.

    The clock starts here rather than inside the graph so processing_seconds covers
    the whole run, including the LLM calls, which is what the manager sees.
    """
    started_at = time.monotonic()
    compiled = build_graph(llm=llm, started_at=started_at)
    initial = build_initial_state(request)
    return compiled.invoke(initial)
