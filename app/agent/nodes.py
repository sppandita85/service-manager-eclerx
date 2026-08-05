"""The individual graph nodes.

Each node takes the state and returns a *partial* state — only the keys it sets.
No node mutates the dict it was given, so LangGraph can merge cleanly and two runs
never share a list.

No SQL lives here; every database call goes through app.db.queries.
"""

from __future__ import annotations

import re
import time
from typing import Any

from app.agent.llm import LLMClient, LLMUnavailable, get_llm
from app.agent.state import AgentState
from app.config import get_settings
from app.db import queries

# ---------------------------------------------------------------------------
# Deterministic term extraction — the fallback when the LLM is unavailable, and
# the floor under a poor LLM response.
# ---------------------------------------------------------------------------

STOPWORDS = frozenset(
    """
a about after again against all also am an and any are aren as at back be because been before
being below between both but by can cannot could couldn did didn do does doesn doing don down
during each few for from further get gets getting got had hadn has hasn have haven having he
her here hers herself him himself his how i if in into is isn it its itself just keep keeps
kept let me more most much must my myself no nor not now of off on once only or other otherwise
our ours ourselves out over own please put same say says see seen several she should shouldn so
some someone something still such sure than that the their theirs them themselves then there
these they this those through to today too two under until up us use used using very want wanted
was wasn we well were weren what when where whether which while who whom why will with without
won would wouldn you your yours yourself
""".split()
)


def extract_terms(text: str, limit: int = 20) -> list[str]:
    """Lowercase content words from free text, in first-appearance order.

    Deliberately dumb and dependency-free: the LLM produces better terms, this only
    has to be good enough that a request still gets a sensible match when Ollama is
    down. Order is preserved rather than sorted by frequency because customer
    requests are short and the first mention is usually the subject of the problem.
    """
    words = re.findall(r"[a-zA-Z][a-zA-Z0-9'-]{2,}", text or "")
    seen: set[str] = set()
    out: list[str] = []
    for raw in words:
        word = raw.lower().strip("'-")
        if len(word) < 3 or word in STOPWORDS or word in seen:
            continue
        seen.add(word)
        out.append(word)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 1. parse_request
# ---------------------------------------------------------------------------

_PARSE_SYSTEM = """You are a service desk triage assistant. You read one inbound customer \
message and reduce it to the underlying technical problem.

Return JSON with exactly two fields:
  "problem_statement": one or two sentences stating the core problem in neutral \
technical language. Name the likely system or component even when the customer does not \
(for example, a customer who says "I cannot connect when working from home" is describing \
a remote access or VPN problem).
  "search_terms": 8 to 15 lowercase single words to search a knowledge base with. Include \
the technical terms the customer did not use but clearly means. Exclude names, dates, \
amounts and pleasantries.

Report only what the message supports. Do not diagnose a cause the message does not \
indicate."""


def parse_request(state: AgentState, llm: LLMClient | None = None) -> dict[str, Any]:
    """Extract the core problem statement and candidate search terms.

    On any LLM failure this falls back to the deterministic tokeniser and records
    parse_used_fallback, so a stopped Ollama degrades the match quality instead of
    failing the request.
    """
    subject = state.get("subject", "") or ""
    body = state.get("body", "") or ""
    raw_text = f"{subject}. {body}".strip()

    fallback_terms = extract_terms(raw_text)
    fallback = {
        "problem_statement": subject.strip() or body.strip()[:200],
        "search_terms": fallback_terms,
        "parse_used_fallback": True,
        "visited_nodes": ["parse_request"],
    }

    # An empty request has nothing to parse; do not spend an LLM call on it.
    if not raw_text.strip(" ."):
        return {**fallback, "errors": ["empty request body"]}

    client = llm or get_llm()
    prompt = f"Subject: {subject}\n\nMessage:\n{body}"
    try:
        parsed = client.complete_json(_PARSE_SYSTEM, prompt)
    except LLMUnavailable as exc:
        return {**fallback, "errors": [f"parse_request fell back to keywords: {exc}"]}

    statement = str(parsed.get("problem_statement", "")).strip()
    terms = parsed.get("search_terms", [])
    terms = [str(t).lower().strip() for t in terms] if isinstance(terms, list) else []
    terms = [t for t in terms if t and len(t) >= 3][:20]

    # A model can return valid JSON with useless contents — llama3.1 quite often
    # writes an excellent problem_statement and then leaves search_terms empty. So
    # mine the statement for terms as well: that is where the technical word the
    # customer never used ("VPN" for "I cannot connect from home") actually appears.
    # Order matters, since the list is truncated: model terms, then terms from the
    # model's own statement, then the customer's raw words as the floor.
    terms = list(dict.fromkeys(terms + extract_terms(statement) + fallback_terms))[:24]
    if not terms:
        terms = fallback_terms

    return {
        "problem_statement": statement or fallback["problem_statement"],
        "search_terms": terms,
        "parse_used_fallback": False,
        "visited_nodes": ["parse_request"],
    }


# ---------------------------------------------------------------------------
# 2. search_knowledge_base
# ---------------------------------------------------------------------------


def search_knowledge_base(state: AgentState) -> dict[str, Any]:
    """Top-N knowledge base candidates, best first. Pure retrieval, no LLM."""
    query_text = " ".join(
        part for part in (state.get("problem_statement", ""), state.get("body", "")) if part
    )
    candidates = queries.search_issues(
        query_text=query_text,
        terms=state.get("search_terms", []),
    )
    return {"candidates": candidates, "visited_nodes": ["search_knowledge_base"]}


# ---------------------------------------------------------------------------
# 3. rank_and_select
# ---------------------------------------------------------------------------


def rank_and_select(state: AgentState) -> dict[str, Any]:
    """Pick the best candidate, or flag no_confident_match below the threshold.

    Confidence is not the raw score. It blends how well the top candidate scored
    against the threshold with how far clear of the runner-up it is — a 0.20 that
    beats second place by 3x is a more trustworthy match than a 0.20 in a dead heat,
    and the manager should see that difference.
    """
    settings = get_settings()
    candidates = state.get("candidates") or []

    if not candidates:
        return {
            "matched_issue": None,
            "match_score": 0.0,
            "no_confident_match": True,
            "agent_confidence": 0.0,
            "visited_nodes": ["rank_and_select"],
        }

    top = candidates[0]
    top_score = float(top.get("match_score") or 0.0)
    runner_up = float(candidates[1].get("match_score") or 0.0) if len(candidates) > 1 else 0.0

    if top_score < settings.match_threshold:
        return {
            "matched_issue": None,
            "match_score": top_score,
            "no_confident_match": True,
            "agent_confidence": 0.0,
            "visited_nodes": ["rank_and_select"],
        }

    # Headroom above the threshold, capped at 1.0 — a score of twice the threshold
    # is already as convincing as the score alone can make it.
    headroom = min(
        1.0, (top_score - settings.match_threshold) / max(settings.match_threshold, 1e-9)
    )
    # Margin over the runner-up, 0 when they are tied.
    margin = 0.0 if top_score <= 0 else max(0.0, (top_score - runner_up) / top_score)
    confidence = round(min(1.0, 0.35 + 0.4 * headroom + 0.25 * margin), 3)

    return {
        "matched_issue": top,
        "match_score": top_score,
        "no_confident_match": False,
        "agent_confidence": confidence,
        "visited_nodes": ["rank_and_select"],
    }


def route_after_ranking(state: AgentState) -> str:
    """Conditional edge: escalate when nothing matched confidently."""
    return "escalate" if state.get("no_confident_match") else "compose_resolution"


# ---------------------------------------------------------------------------
# 4a. compose_resolution
# ---------------------------------------------------------------------------

_COMPOSE_SYSTEM = """You are a service desk agent writing a reply to a customer.

You will be given a customer's message and the APPROVED RESOLUTION STEPS from the \
company knowledge base.

Absolute rules:
- Use ONLY the approved steps. Do not add, invent, merge in, or infer any step, tool, \
setting, version, URL, contact or timeframe that is not written in the approved steps.
- Do not remove a step. Every approved step must appear in your reply.
- Keep the order of the steps.
- You may only change the wording: address the customer by name, mirror the words they \
used for their problem, and make each step readable as an instruction to them.
- If an approved step is for internal staff rather than the customer, still include it, \
phrased as what the support team will do.

Write a short greeting, then the steps as a numbered list, then one closing line. \
No preamble about what you are doing."""


def compose_resolution(state: AgentState, llm: LLMClient | None = None) -> dict[str, Any]:
    """Tailor the retrieved resolution to this customer's wording.

    The LLM may only rephrase. If it is unavailable, the stored steps are sent
    verbatim — which is always safe, because they are the source of truth.
    """
    issue = state.get("matched_issue")
    if not issue:  # defensive: the router should never send us here without one
        return {
            "proposed_resolution": "",
            "reasoning": "No matched issue was available to compose from.",
            "visited_nodes": ["compose_resolution"],
            "errors": ["compose_resolution reached without a matched issue"],
        }

    steps = issue["resolution_steps"]
    reasoning = explain_match(state, issue)

    verbatim = {
        "proposed_resolution": steps,
        "reasoning": reasoning,
        "visited_nodes": ["compose_resolution"],
    }

    client = llm or get_llm()
    prompt = (
        f"Customer name: {state.get('customer_name', 'there')}\n"
        f"Customer's message:\n{state.get('body', '')}\n\n"
        f"Knowledge base article: {issue['issue_code']} — {issue['issue_title']}\n\n"
        f"APPROVED RESOLUTION STEPS (use only these):\n{steps}"
    )
    try:
        drafted = client.complete(_COMPOSE_SYSTEM, prompt, temperature=0.2)
    except LLMUnavailable as exc:
        return {**verbatim, "errors": [f"compose_resolution sent stored steps verbatim: {exc}"]}

    drafted = drafted.strip()
    if not drafted:
        return {**verbatim, "errors": ["compose_resolution got an empty draft"]}

    return {
        "proposed_resolution": drafted,
        "reasoning": reasoning,
        "visited_nodes": ["compose_resolution"],
    }


def explain_match(state: AgentState, issue: dict[str, Any]) -> str:
    """Plain-language account of why this article was matched, for the manager.

    Built from the search sub-scores rather than asked of the LLM, so the
    explanation always reflects what the retrieval actually did.
    """
    overlap = sorted(set(state.get("search_terms", [])) & set(issue.get("keywords") or []))
    parts = [
        f"Matched {issue['issue_code']} ({issue['issue_title']}) "
        f"with a combined score of {float(issue.get('match_score') or 0):.3f}."
    ]
    if overlap:
        parts.append("Shared keywords: " + ", ".join(overlap) + ".")
    parts.append(
        "Signal breakdown — full-text {:.3f}, keyword overlap {:.3f}, fuzzy/typo {:.3f}.".format(
            float(issue.get("fts_score") or 0),
            float(issue.get("keyword_score") or 0),
            float(issue.get("trgm_score") or 0),
        )
    )
    if float(issue.get("trgm_score") or 0) > float(issue.get("keyword_score") or 0):
        parts.append(
            "The fuzzy signal carried this match, which usually means the customer "
            "misspelled the key terms."
        )
    return " ".join(parts)


# ---------------------------------------------------------------------------
# 4b. escalate
# ---------------------------------------------------------------------------


def escalate(state: AgentState) -> dict[str, Any]:
    """Produce an escalation note instead of a resolution.

    No LLM call: when the knowledge base has no answer, the honest output is a
    handover note naming what was searched, not generated prose that might read
    like a resolution.
    """
    settings = get_settings()
    candidates = state.get("candidates") or []
    top_score = float(candidates[0].get("match_score") or 0.0) if candidates else 0.0

    lines = [
        f"ESCALATION — no confident knowledge base match for {state.get('request_ref', '')}.",
        "",
        f"Problem as understood: {state.get('problem_statement') or '(could not be parsed)'}",
        "",
        f"Best candidate scored {top_score:.3f}, below the {settings.match_threshold:.2f} "
        "confidence threshold.",
    ]
    if candidates:
        lines.append("")
        lines.append("Closest articles considered:")
        lines.extend(
            f"  - {c['issue_code']} {c['issue_title']} (score {float(c.get('match_score') or 0):.3f})"
            for c in candidates
        )
    lines += [
        "",
        "Recommended: assign to a specialist for manual diagnosis. If this turns out to be "
        "a recurring problem, add an article to the knowledge base so it matches next time.",
    ]

    note = "\n".join(lines)
    reasoning = (
        f"No article scored above the {settings.match_threshold:.2f} threshold "
        f"(best was {top_score:.3f}), so the agent escalated rather than proposing "
        "a resolution it could not support."
    )
    return {
        "proposed_resolution": note,
        "reasoning": reasoning,
        "escalated": True,
        "agent_confidence": 0.0,
        "visited_nodes": ["escalate"],
    }


# ---------------------------------------------------------------------------
# 5. log_result
# ---------------------------------------------------------------------------


def log_result(state: AgentState, started_at: float | None = None) -> dict[str, Any]:
    """Write the audit row. Always exactly one row per run."""
    elapsed = state.get("processing_seconds") or 0.0
    if started_at is not None:
        elapsed = round(time.monotonic() - started_at, 3)

    issue = state.get("matched_issue")
    log_id = queries.insert_resolution_log(
        request_id=state["request_id"],
        matched_issue_id=issue["id"] if issue else None,
        match_score=state.get("match_score", 0.0),
        proposed_resolution=state.get("proposed_resolution", ""),
        agent_confidence=state.get("agent_confidence", 0.0),
        manager_action="Pending",
        processing_seconds=elapsed,
    )
    return {
        "log_id": log_id,
        "processing_seconds": elapsed,
        "visited_nodes": ["log_result"],
    }
