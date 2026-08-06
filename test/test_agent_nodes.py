"""Each graph node in isolation. No test here makes a live Ollama call."""

from __future__ import annotations

import re

import pytest
from fakes import BrokenLLM, FakeLLM

from app.agent import nodes
from app.agent.state import build_initial_state
from app.config import get_settings

# --- extract_terms ---------------------------------------------------------


@pytest.mark.unit
def test_extract_terms_keeps_content_words_and_drops_stopwords():
    terms = nodes.extract_terms("The printer is offline and it will not print my documents")

    assert "printer" in terms
    assert "offline" in terms
    assert "documents" in terms
    assert "the" not in terms
    assert "and" not in terms


@pytest.mark.unit
def test_extract_terms_lowercases_and_deduplicates():
    terms = nodes.extract_terms("Printer PRINTER printer offline")
    assert terms.count("printer") == 1
    assert terms == [t.lower() for t in terms]


@pytest.mark.unit
def test_extract_terms_preserves_first_appearance_order():
    assert nodes.extract_terms("zebra apple mango") == ["zebra", "apple", "mango"]


@pytest.mark.unit
def test_extract_terms_respects_the_limit():
    text = " ".join(f"word{i}" for i in range(50))
    assert len(nodes.extract_terms(text, limit=7)) == 7


@pytest.mark.unit
@pytest.mark.parametrize("text", ["", "   ", None, "a I to", "!!! ??? 123"])
def test_extract_terms_survives_empty_and_junk_input(text):
    assert nodes.extract_terms(text) == []


# --- parse_request ---------------------------------------------------------


@pytest.mark.unit
def test_parse_request_uses_the_llm_statement_and_terms():
    state = build_initial_state(
        {"id": 1, "request_ref": "REQ-X", "subject": "Cannot print", "body": "nothing comes out"}
    )
    llm = FakeLLM(
        json_response={
            "problem_statement": "The network printer is offline.",
            "search_terms": ["printer", "offline", "spooler"],
        }
    )

    result = nodes.parse_request(state, llm=llm)

    assert result["problem_statement"] == "The network printer is offline."
    assert result["search_terms"][:3] == ["printer", "offline", "spooler"]
    assert result["parse_used_fallback"] is False
    assert result["visited_nodes"] == ["parse_request"]


@pytest.mark.unit
def test_parse_request_mines_terms_out_of_the_models_own_statement():
    """llama3.1 often writes a good statement and leaves search_terms empty. The
    statement is where the technical word the customer never used appears."""
    state = build_initial_state(
        {
            "id": 1,
            "request_ref": "REQ-X",
            "subject": "Working from home is impossible",
            "body": "the connection cuts out every few minutes",
        }
    )
    llm = FakeLLM(
        json_response={
            "problem_statement": "Remote access VPN tunnel drops repeatedly.",
            "search_terms": [],
        }
    )

    result = nodes.parse_request(state, llm=llm)

    assert "vpn" in result["search_terms"], "the statement's terms must be searched"
    assert "tunnel" in result["search_terms"]


@pytest.mark.unit
def test_parse_request_keeps_the_customers_own_words_as_a_floor():
    state = build_initial_state(
        {"id": 1, "request_ref": "REQ-X", "subject": "", "body": "my spreadsheet is corrupt"}
    )
    llm = FakeLLM(json_response={"problem_statement": "File damage.", "search_terms": ["file"]})

    result = nodes.parse_request(state, llm=llm)

    assert "spreadsheet" in result["search_terms"]
    assert "corrupt" in result["search_terms"]


@pytest.mark.unit
def test_parse_request_falls_back_to_the_tokeniser_when_ollama_is_down():
    state = build_initial_state(
        {"id": 1, "request_ref": "REQ-X", "subject": "Printer offline", "body": "nothing prints"}
    )

    result = nodes.parse_request(state, llm=BrokenLLM())

    assert result["parse_used_fallback"] is True
    assert "printer" in result["search_terms"]
    assert result["errors"], "the fallback must be recorded, not silent"


@pytest.mark.unit
@pytest.mark.parametrize("bad_response", [{}, {"search_terms": "not a list"}, {"junk": 1}])
def test_parse_request_tolerates_a_useless_llm_response(bad_response):
    state = build_initial_state(
        {"id": 1, "request_ref": "REQ-X", "subject": "Printer offline", "body": "nothing prints"}
    )

    result = nodes.parse_request(state, llm=FakeLLM(json_response=bad_response))

    assert "printer" in result["search_terms"]
    assert result["problem_statement"]


@pytest.mark.unit
def test_parse_request_does_not_call_the_llm_for_an_empty_body():
    state = build_initial_state({"id": 1, "request_ref": "REQ-X", "subject": "", "body": ""})
    llm = FakeLLM()

    result = nodes.parse_request(state, llm=llm)

    assert llm.calls == [], "an empty request should not cost an LLM call"
    assert result["search_terms"] == []
    assert "empty request body" in result["errors"]


@pytest.mark.unit
def test_parse_request_does_not_mutate_the_state_it_was_given():
    state = build_initial_state(
        {"id": 1, "request_ref": "REQ-X", "subject": "Printer", "body": "offline"}
    )
    before = dict(state)

    nodes.parse_request(state, llm=FakeLLM())

    assert state == before


# --- search_knowledge_base -------------------------------------------------


@pytest.mark.db
def test_search_node_returns_top_n_sorted_descending(clean_slate, request_by_ref):
    state = build_initial_state(request_by_ref("REQ-1002"))
    state["search_terms"] = nodes.extract_terms(state["body"])
    state["problem_statement"] = "duplicate charge on card"

    result = nodes.search_knowledge_base(state)

    candidates = result["candidates"]
    assert len(candidates) == get_settings().search_top_n
    scores = [float(c["match_score"]) for c in candidates]
    assert scores == sorted(scores, reverse=True)
    assert result["visited_nodes"] == ["search_knowledge_base"]


@pytest.mark.db
def test_search_node_handles_no_terms(clean_slate, request_by_ref):
    state = build_initial_state(request_by_ref("REQ-1002"))
    result = nodes.search_knowledge_base(state)
    assert len(result["candidates"]) == get_settings().search_top_n


# --- rank_and_select -------------------------------------------------------


def _candidate(code: str, score: float) -> dict:
    return {
        "id": 1,
        "issue_code": code,
        "issue_title": f"{code} title",
        "category": "Network",
        "resolution_steps": "1. Do the thing.\n2. Do the other thing.",
        "keywords": ["alpha"],
        "match_score": score,
        "fts_score": score,
        "keyword_score": 0.0,
        "trgm_score": 0.0,
    }


@pytest.mark.unit
def test_rank_and_select_picks_the_top_candidate_above_the_threshold():
    threshold = get_settings().match_threshold
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["candidates"] = [
        _candidate("AAA-001", threshold * 3),
        _candidate("BBB-002", threshold * 1.2),
    ]

    result = nodes.rank_and_select(state)

    assert result["no_confident_match"] is False
    assert result["matched_issue"]["issue_code"] == "AAA-001"
    assert result["agent_confidence"] > 0


@pytest.mark.unit
def test_rank_and_select_flags_no_confident_match_below_the_threshold():
    threshold = get_settings().match_threshold
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["candidates"] = [_candidate("AAA-001", threshold * 0.5)]

    result = nodes.rank_and_select(state)

    assert result["no_confident_match"] is True
    assert result["matched_issue"] is None
    assert result["agent_confidence"] == 0.0


@pytest.mark.unit
def test_rank_and_select_handles_no_candidates_at_all():
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["candidates"] = []

    result = nodes.rank_and_select(state)

    assert result["no_confident_match"] is True
    assert result["match_score"] == 0.0


@pytest.mark.unit
def test_a_clear_winner_is_more_confident_than_a_dead_heat():
    """Two runs with the same top score should not report the same confidence when
    one of them barely beat the runner-up."""
    threshold = get_settings().match_threshold
    top = threshold * 2

    clear = build_initial_state({"id": 1, "request_ref": "R"})
    clear["candidates"] = [_candidate("AAA-001", top), _candidate("BBB-002", top * 0.2)]

    tied = build_initial_state({"id": 1, "request_ref": "R"})
    tied["candidates"] = [_candidate("AAA-001", top), _candidate("BBB-002", top * 0.99)]

    assert (
        nodes.rank_and_select(clear)["agent_confidence"]
        > nodes.rank_and_select(tied)["agent_confidence"]
    )


@pytest.mark.unit
def test_confidence_never_exceeds_one():
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["candidates"] = [_candidate("AAA-001", 1.0)]
    assert 0.0 <= nodes.rank_and_select(state)["agent_confidence"] <= 1.0


@pytest.mark.unit
@pytest.mark.parametrize(
    ("no_match", "expected"),
    [(True, "escalate"), (False, "compose_resolution")],
)
def test_route_after_ranking(no_match, expected):
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["no_confident_match"] = no_match
    assert nodes.route_after_ranking(state) == expected


# --- compose_resolution ----------------------------------------------------


@pytest.mark.unit
def test_compose_resolution_prompt_forbids_inventing_steps():
    """The no-invention rule is enforced in the prompt, so assert it is actually
    there — a silent edit to the system prompt would remove the guarantee."""
    state = build_initial_state({"id": 1, "request_ref": "R", "body": "help"})
    state["matched_issue"] = _candidate("AAA-001", 0.5)
    llm = FakeLLM()

    nodes.compose_resolution(state, llm=llm)

    system = llm.calls[0]["system"].lower()
    assert "only" in system
    assert "do not add" in system or "not invent" in system
    assert "do not remove a step" in system


@pytest.mark.unit
def test_compose_resolution_passes_the_stored_steps_to_the_llm():
    state = build_initial_state({"id": 1, "request_ref": "R", "body": "help"})
    issue = _candidate("AAA-001", 0.5)
    state["matched_issue"] = issue
    llm = FakeLLM()

    nodes.compose_resolution(state, llm=llm)

    assert issue["resolution_steps"] in llm.calls[0]["prompt"]


@pytest.mark.db
def test_composed_output_introduces_no_step_absent_from_the_source(
    clean_slate, issue_by_code, request_by_ref
):
    """The load-bearing guarantee: the model may rephrase, never invent.

    Every imperative verb the draft uses is checked against the stored article. A
    fake that echoes the steps back must pass; a fake that adds a step must fail,
    which is what the second half asserts — otherwise this test could pass while
    checking nothing.
    """
    issue = issue_by_code("HDW-002")
    state = build_initial_state(request_by_ref("REQ-1004"))
    state["matched_issue"] = dict(issue) | {"match_score": 0.5, "fts_score": 0.4}

    faithful = FakeLLM(text_response=f"Hello Tom,\n\n{issue['resolution_steps']}\n\nThanks.")
    result = nodes.compose_resolution(state, llm=faithful)

    source_words = set(re.findall(r"[a-z]{4,}", issue["resolution_steps"].lower()))
    draft_words = set(re.findall(r"[a-z]{4,}", result["proposed_resolution"].lower()))
    greeting = {"hello", "thanks", "your", "please", "here", "steps", "resolve", "issue"}
    invented = draft_words - source_words - greeting
    assert not invented, f"the draft introduced words absent from the article: {sorted(invented)}"

    # Prove the check above can actually fail.
    rogue = FakeLLM(text_response="6. Reformat the hard drive and reinstall the operating system.")
    rogue_result = nodes.compose_resolution(state, llm=rogue)
    rogue_words = set(re.findall(r"[a-z]{4,}", rogue_result["proposed_resolution"].lower()))
    assert rogue_words - source_words - greeting, "the invention check is not detecting anything"


@pytest.mark.unit
def test_compose_resolution_sends_the_stored_steps_verbatim_when_ollama_is_down():
    """Falling back to the approved text is always safe — it is the source of truth."""
    issue = _candidate("AAA-001", 0.5)
    state = build_initial_state({"id": 1, "request_ref": "R", "body": "help"})
    state["matched_issue"] = issue

    result = nodes.compose_resolution(state, llm=BrokenLLM())

    assert result["proposed_resolution"] == issue["resolution_steps"]
    assert result["errors"]


@pytest.mark.unit
def test_compose_resolution_rejects_an_empty_draft():
    issue = _candidate("AAA-001", 0.5)
    state = build_initial_state({"id": 1, "request_ref": "R", "body": "help"})
    state["matched_issue"] = issue

    result = nodes.compose_resolution(state, llm=FakeLLM(text_response="   "))

    assert result["proposed_resolution"] == issue["resolution_steps"]


@pytest.mark.unit
def test_compose_resolution_without_a_matched_issue_does_not_crash():
    state = build_initial_state({"id": 1, "request_ref": "R", "body": "help"})
    state["matched_issue"] = None

    result = nodes.compose_resolution(state, llm=FakeLLM())

    assert result["proposed_resolution"] == ""
    assert result["errors"]


@pytest.mark.unit
def test_explain_match_names_the_article_and_the_signal_breakdown():
    state = build_initial_state({"id": 1, "request_ref": "R"})
    state["search_terms"] = ["alpha", "beta"]
    issue = _candidate("AAA-001", 0.42)

    explanation = nodes.explain_match(state, issue)

    assert "AAA-001" in explanation
    assert "0.420" in explanation
    assert "alpha" in explanation, "shared keywords should be named"
    assert "full-text" in explanation


@pytest.mark.unit
def test_explain_match_calls_out_a_fuzzy_carried_match():
    state = build_initial_state({"id": 1, "request_ref": "R"})
    issue = _candidate("AAA-001", 0.3) | {"trgm_score": 0.5, "keyword_score": 0.1}

    assert "misspelled" in nodes.explain_match(state, issue)


# --- escalate --------------------------------------------------------------


@pytest.mark.unit
def test_escalate_produces_a_note_not_a_resolution():
    state = build_initial_state({"id": 1, "request_ref": "REQ-1018"})
    state["problem_statement"] = "A contract question."
    state["candidates"] = [_candidate("BIL-003", 0.07)]

    result = nodes.escalate(state)

    assert result["escalated"] is True
    assert result["agent_confidence"] == 0.0
    assert "ESCALATION" in result["proposed_resolution"]
    assert "REQ-1018" in result["proposed_resolution"]
    assert "BIL-003" in result["proposed_resolution"], "the near misses should be listed"
    assert result["visited_nodes"] == ["escalate"]


@pytest.mark.unit
def test_escalate_works_with_no_candidates():
    state = build_initial_state({"id": 1, "request_ref": "REQ-X"})
    state["candidates"] = []

    result = nodes.escalate(state)

    assert result["escalated"] is True
    assert "0.000" in result["proposed_resolution"]


# --- log_result ------------------------------------------------------------


@pytest.mark.db
def test_log_result_writes_exactly_one_row_with_correct_foreign_keys(
    clean_slate, request_by_ref, issue_by_code
):
    from app.db import queries

    request = request_by_ref("REQ-1002")
    issue = issue_by_code("BIL-001")
    state = build_initial_state(request)
    state["matched_issue"] = dict(issue)
    state["match_score"] = 0.235
    state["agent_confidence"] = 0.9
    state["proposed_resolution"] = "Refund the duplicate."

    result = nodes.log_result(state)

    rows = queries.fetch_logs_for_request(request["id"])
    assert len(rows) == 1
    assert rows[0]["id"] == result["log_id"]
    assert rows[0]["request_id"] == request["id"]
    assert rows[0]["matched_issue_id"] == issue["id"]
    assert rows[0]["manager_action"] == "Pending"


@pytest.mark.db
def test_log_result_records_a_null_issue_for_an_escalation(clean_slate, request_by_ref):
    from app.db import queries

    request = request_by_ref("REQ-1018")
    state = build_initial_state(request)
    state["matched_issue"] = None
    state["proposed_resolution"] = "ESCALATION"

    nodes.log_result(state)

    rows = queries.fetch_logs_for_request(request["id"])
    assert len(rows) == 1
    assert rows[0]["matched_issue_id"] is None


@pytest.mark.db
def test_log_result_measures_elapsed_time(clean_slate, request_by_ref):
    import time

    request = request_by_ref("REQ-1002")
    state = build_initial_state(request)

    result = nodes.log_result(state, started_at=time.monotonic() - 2.0)

    assert result["processing_seconds"] >= 2.0
